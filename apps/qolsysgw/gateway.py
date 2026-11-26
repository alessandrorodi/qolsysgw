import inspect
import logging
import uuid

from typing import Optional

from appdaemon.plugins.mqtt.mqttapi import Mqtt

from mqtt.exceptions import MqttPluginUnavailableException
from mqtt.listener import MqttQolsysControlListener
from mqtt.listener import MqttQolsysEventListener
from mqtt.updater import MqttUpdater
from mqtt.updater import MqttWrapperFactory

from qolsys.config import QolsysGatewayConfig
from qolsys.control import QolsysControl
from qolsys.events import QolsysEvent
from qolsys.events import QolsysEventAlarm
from qolsys.events import QolsysEventArming
from qolsys.events import QolsysEventError
from qolsys.events import QolsysEventInfoSecureArm
from qolsys.events import QolsysEventInfoSummary
from qolsys.events import QolsysEventZoneEventActive
from qolsys.events import QolsysEventZoneEventAdd
from qolsys.events import QolsysEventZoneEventUpdate
from qolsys.exceptions import InvalidUserCodeException
from qolsys.exceptions import MissingUserCodeException
from qolsys.partition import QolsysPartition
from qolsys.socket import QolsysSocket
from qolsys.state import QolsysState


LOGGER = logging.getLogger(__name__)

# The loggers of this app: this module, and the qolsys and mqtt packages
_APP_LOGGER_NAMES = (
    __name__,
    QolsysSocket.__module__.split('.')[0],
    MqttUpdater.__module__.split('.')[0],
)


class AppDaemonLoggingFilter(logging.Filter):
    def __init__(self, app, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._app = app

    def check_app(self, app):
        return self._app.name == app.name

    def filter(self, record):
        record.app_name = self._app.name
        return True


class AppDaemonLoggingHandler(logging.Handler):
    _FORMATTER = logging.Formatter()

    def __init__(self, app):
        super().__init__()
        self._app = app

    def check_app(self, app):
        return self._app.name == app.name

    def emit(self, record):
        if hasattr(record, 'app_name') and record.app_name != self._app.name:
            return

        try:
            message = record.getMessage()
            if record.exc_info:
                message += '\n' + self._FORMATTER.formatException(record.exc_info)
            self._app.log(message, level=record.levelname)
        except Exception:
            # A logging handler must never raise into the code that logs
            self.handleError(record)


def fqcn(o):
    cls = o if type(o) == type else o.__class__  # noqa: E721
    mod = cls.__module__
    if mod == 'builtins':
        return cls.__qualname__
    return f'{mod}.{cls.__qualname__}'


def _belongs_to_app(obj, klass, app):
    # Compared by name rather than with isinstance(), as an app reload
    # re-imports this module and creates new classes
    return (fqcn(obj) == fqcn(klass) and
            hasattr(obj, 'check_app') and obj.check_app(app))


class QolsysGateway(Mqtt):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._qolsys_socket = None
        self._factory = None
        self._state = None
        self._cfg = None
        self._session_token = None
        self._is_terminated = False
        self._redirect_logging()

    def _redirect_logging(self):
        # Add a handler for the logging module that will convert the
        # calls to AppDaemon's logger with the self instance, so that
        # we can simply use logging in the rest of the application. The
        # handler and filter of a previous instance of this app (reload)
        # are replaced rather than stacked.
        rlogger = logging.getLogger()
        rlogger.handlers = [
            h for h in rlogger.handlers
            if not _belongs_to_app(h, AppDaemonLoggingHandler, self)
        ]
        rlogger.addHandler(AppDaemonLoggingHandler(self))

        # Add a filter on the main LOGGER object to add the application
        # name in the logs, store that filter in the app object so we
        # could also use it from other modules
        for f in list(LOGGER.filters):
            if _belongs_to_app(f, AppDaemonLoggingFilter, self):
                LOGGER.removeFilter(f)
        self._log_filter = AppDaemonLoggingFilter(self)
        LOGGER.addFilter(self._log_filter)

        # Only create the records AppDaemon will show for this app (its
        # `log_level` in apps.yaml), and only on our own loggers: the root
        # logger is shared by every app and library of the process
        level = self._app_log_level()
        for name in _APP_LOGGER_NAMES:
            logging.getLogger(name).setLevel(level)

    def _app_log_level(self):
        app_logger = getattr(self, 'logger', None)
        if isinstance(app_logger, logging.Logger):
            return app_logger.getEffectiveLevel()

        # No AppDaemon logger to follow: keep everything, and let
        # AppDaemon filter what it shows
        return logging.DEBUG

    async def initialize(self):
        LOGGER.info('Starting')
        self._is_terminated = False

        cfg = self._cfg = QolsysGatewayConfig(self.args)

        # Depending on the AppDaemon version, get_plugin_config() returns the
        # config directly or something to await (a coroutine or a task).
        # Guessing from version ranges broke repeatedly (#176, #177, #180),
        # so check what we actually got back
        mqtt_plugin_cfg = self.get_plugin_config(namespace=cfg.mqtt_namespace)
        if inspect.isawaitable(mqtt_plugin_cfg):
            mqtt_plugin_cfg = await mqtt_plugin_cfg

        if mqtt_plugin_cfg is None:
            raise MqttPluginUnavailableException(
                'Unable to load the MQTT Plugin from AppDaemon, have you '
                'configured the MQTT plugin properly in appdaemon.yaml?')

        self._session_token = str(uuid.uuid4())

        self._factory = MqttWrapperFactory(
            mqtt_publish=self.mqtt_publish,
            cfg=cfg,
            mqtt_plugin_cfg=mqtt_plugin_cfg,
            session_token=self._session_token,
        )

        self._state = QolsysState()
        try:
            self._factory.wrap(self._state).set_unavailable()
        except Exception:
            LOGGER.exception('Error setting state unavailable; pursuing')

        MqttUpdater(
            state=self._state,
            factory=self._factory
        )

        # The MQTT plugin subscribes to its own `client_topics` on connect, so
        # the listeners need it to know whether they still have to subscribe
        # themselves; subscribing on top of an existing subscription makes the
        # broker deliver every message twice (see mqtt/listener.py)
        client_topics = mqtt_plugin_cfg.get('client_topics')

        MqttQolsysEventListener(
            app=self,
            namespace=cfg.mqtt_namespace,
            topic=cfg.event_topic,
            callback=self.mqtt_event_callback,
            client_topics=client_topics,
        )

        MqttQolsysControlListener(
            app=self,
            namespace=cfg.mqtt_namespace,
            topic=cfg.control_topic,
            callback=self.mqtt_control_callback,
            client_topics=client_topics,
        )

        self._qolsys_socket = QolsysSocket(
            hostname=cfg.panel_host,
            port=cfg.panel_port,
            token=cfg.panel_token,
            callback=self.qolsys_event_callback,
            connected_callback=self.qolsys_connected_callback,
            disconnected_callback=self.qolsys_disconnected_callback,
        )
        self.create_task(self._qolsys_socket.listen())
        self.create_task(self._qolsys_socket.keep_alive())

        LOGGER.info('Started')

    async def terminate(self):
        LOGGER.info('Terminating')

        if not self._state or not self._factory:
            LOGGER.info('No state or factory, nothing to terminate.')
            return

        # Every entity is attempted even if one fails, so as many as
        # possible show as unavailable in Home Assistant
        try:
            self._factory.wrap(self._state).set_unavailable()
        except Exception:
            LOGGER.exception('Error setting state unavailable')

        for partition in self._state.partitions:
            for sensor in partition.sensors:
                try:
                    self._factory.wrap(sensor).set_unavailable()
                except Exception:
                    LOGGER.exception(f"Error setting sensor '{sensor.id}' "
                                     f"({sensor.name}) unavailable")

            try:
                self._factory.wrap(partition).set_unavailable()
            except Exception:
                LOGGER.exception(f"Error setting partition '{partition.id}' "
                                 f"({partition.name}) unavailable")

        self._is_terminated = True
        LOGGER.info('Terminated')

    async def qolsys_connected_callback(self):
        LOGGER.debug('Qolsys callback for connection event')
        self._factory.wrap(self._state).configure()

    async def qolsys_disconnected_callback(self):
        if self._is_terminated:
            return

        LOGGER.debug('Qolsys callback for disconnection event')
        self._factory.wrap(self._state).set_unavailable()

    async def qolsys_event_callback(self, event: QolsysEvent):
        LOGGER.debug(f'Qolsys callback for event: {event}')
        await self.mqtt_publish(
            namespace=self._cfg.mqtt_namespace,
            topic=self._cfg.event_topic,
            payload=event.raw_str,
        )

    def _find_partition(self, partition_id) -> Optional[QolsysPartition]:
        partition = self._state.partition(partition_id)
        if partition is None:
            LOGGER.warning(f'Partition {partition_id} not found')
        return partition

    async def mqtt_event_callback(self, event: QolsysEvent):
        LOGGER.debug(f'MQTT callback for event: {event}')

        if isinstance(event, QolsysEventInfoSummary):
            self._state.update(event)

        elif isinstance(event, QolsysEventInfoSecureArm):
            LOGGER.debug(f'INFO SecureArm partition_id={event.partition_id} '
                         f'value={event.value}')

            partition = self._find_partition(event.partition_id)
            if partition is not None:
                partition.secure_arm = event.value

        elif isinstance(event, QolsysEventZoneEventActive):
            LOGGER.debug(f'ACTIVE zone={event.zone}')

            if event.zone.status.lower() == 'open':
                self._state.zone_open(event.zone.id)
            else:
                self._state.zone_closed(event.zone.id)

        elif isinstance(event, QolsysEventZoneEventUpdate):
            LOGGER.debug(f'UPDATE zone={event.zone}')

            # This event provides a full zone object, so we need to provide
            # it our current partition object
            partition = self._find_partition(event.zone.partition_id)
            if partition is not None:
                event.zone.partition = partition
                self._state.zone_update(event.zone)

        elif isinstance(event, QolsysEventZoneEventAdd):
            LOGGER.debug(f'ADD zone={event.zone}')

            # This event provides a full zone object, so we need to provide
            # it our current partition object
            partition = self._find_partition(event.zone.partition_id)
            if partition is not None:
                event.zone.partition = partition
                self._state.zone_add(event.zone)

        elif isinstance(event, QolsysEventArming):
            LOGGER.debug(f'ARMING partition_id={event.partition_id} '
                         f'status={event.arming_type}')

            partition = self._find_partition(event.partition_id)
            if partition is not None:
                partition.status = event.arming_type

        elif isinstance(event, QolsysEventAlarm):
            LOGGER.debug(f'ALARM partition_id={event.partition_id}')

            partition = self._find_partition(event.partition_id)
            if partition is not None:
                partition.triggered(alarm_type=event.alarm_type)

        elif isinstance(event, QolsysEventError):
            LOGGER.debug(f'ERROR partition_id={event.partition_id}')

            partition = self._find_partition(event.partition_id)
            if partition is not None:
                partition.errored(error_type=event.error_type,
                                  error_description=event.description)

        else:
            LOGGER.info(f'UNCAUGHT event {event}; ignored')

    async def mqtt_control_callback(self, control: QolsysControl):
        if control.session_token != self._session_token and (
                self._cfg.user_control_token is None or
                control.session_token != self._cfg.user_control_token):
            LOGGER.error(f'invalid session token for {control}')
            return

        if control.requires_config:
            control.configure(self._cfg, self._state)

        try:
            control.check()
        except (MissingUserCodeException, InvalidUserCodeException) as e:
            LOGGER.error(f'{e} for control event {control}')
            return

        action = control.action
        if action is None:
            LOGGER.info(f'Action missing for control event {control}')
            return

        await self._qolsys_socket.send(action)
