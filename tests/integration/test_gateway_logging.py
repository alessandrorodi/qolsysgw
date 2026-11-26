import logging
import unittest

import testenv  # noqa: F401

import gateway
from gateway import AppDaemonLoggingFilter
from gateway import AppDaemonLoggingHandler
from gateway import QolsysGateway


class _FakeApp(object):
    def __init__(self, name='fake_app'):
        self.name = name
        self.logged = []

    def log(self, msg, level=None):
        self.logged.append((level, msg))


class TestIntegrationGatewayLogging(unittest.TestCase):

    def setUp(self):
        # Restore the logging configuration the gateway touches
        root = logging.getLogger()
        self.addCleanup(setattr, root, 'handlers', list(root.handlers))
        self.addCleanup(root.setLevel, root.level)
        for name in gateway._APP_LOGGER_NAMES:
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
        self.addCleanup(setattr, gateway.LOGGER, 'filters',
                        list(gateway.LOGGER.filters))

    def _gateway_with_app_logger(self, level):
        app_logger = logging.getLogger('test.appdaemon.qolsys_panel')
        app_logger.setLevel(level)
        self.addCleanup(app_logger.setLevel, logging.NOTSET)

        class _Gateway(QolsysGateway):
            def __init__(self, *args, **kwargs):
                # AppDaemon sets `logger` (with the app's `log_level`) before
                # the app's own __init__ code runs
                self.logger = app_logger
                super().__init__(*args, **kwargs)

        return _Gateway()

    def test_integration_own_loggers_follow_the_app_log_level(self):
        root_level = logging.getLogger().level

        self._gateway_with_app_logger(logging.INFO)

        self.assertEqual(('gateway', 'qolsys', 'mqtt'), gateway._APP_LOGGER_NAMES)
        for name in gateway._APP_LOGGER_NAMES:
            self.assertEqual(logging.INFO, logging.getLogger(name).level, name)
        self.assertFalse(logging.getLogger('qolsys.socket').isEnabledFor(logging.DEBUG))

        # The root logger is shared with every other app and library
        self.assertEqual(root_level, logging.getLogger().level)

    def test_integration_debug_app_log_level_keeps_debug_records(self):
        self._gateway_with_app_logger(logging.DEBUG)

        self.assertTrue(logging.getLogger('qolsys.socket').isEnabledFor(logging.DEBUG))

    def test_integration_without_app_logger_everything_is_kept(self):
        QolsysGateway()

        for name in gateway._APP_LOGGER_NAMES:
            self.assertEqual(logging.DEBUG, logging.getLogger(name).level, name)

    def test_integration_reinit_does_not_stack_filters_or_handlers(self):
        # Two instances with the same app name, as on an app reload
        first = QolsysGateway()
        second = QolsysGateway()
        second.name = first.name
        second._redirect_logging()

        filters = [f for f in gateway.LOGGER.filters
                   if isinstance(f, AppDaemonLoggingFilter) and f.check_app(first)]
        handlers = [h for h in logging.getLogger().handlers
                    if isinstance(h, AppDaemonLoggingHandler) and h.check_app(first)]
        self.assertEqual(1, len(filters))
        self.assertEqual(1, len(handlers))

    def test_integration_handler_formats_tracebacks_like_logging(self):
        app = _FakeApp()
        handler = AppDaemonLoggingHandler(app)
        logger = logging.getLogger('test.gateway.handler')
        logger.propagate = False
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        try:
            try:
                raise KeyError('inner')
            except KeyError as e:
                raise ValueError('outer') from e
        except ValueError:
            logger.exception('it failed')

        level, message = app.logged[-1]
        self.assertEqual('ERROR', level)
        self.assertTrue(message.startswith('it failed\nTraceback (most recent call last):\n'))
        self.assertIn('KeyError', message)  # chained cause is kept
        self.assertTrue(message.endswith('ValueError: outer'))
        self.assertNotIn('\n\n  File', message)

    def test_integration_handler_does_not_raise(self):
        class _BrokenApp(_FakeApp):
            def log(self, msg, level=None):
                raise RuntimeError('AppDaemon logging is gone')

        handler = AppDaemonLoggingHandler(_BrokenApp())
        record = logging.LogRecord('test', logging.INFO, __file__, 1,
                                   'message', None, None)

        raise_exceptions = logging.raiseExceptions
        logging.raiseExceptions = False
        self.addCleanup(setattr, logging, 'raiseExceptions', raise_exceptions)

        handler.emit(record)  # must not raise


if __name__ == '__main__':
    unittest.main()
