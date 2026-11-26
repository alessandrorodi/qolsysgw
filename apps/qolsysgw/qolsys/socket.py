import asyncio
import json
import logging
import socket as _socket
import ssl
import time

from typing import Awaitable
from typing import Callable
from typing import Optional

from qolsys.actions import QolsysAction
from qolsys.actions import QolsysActionInfo
from qolsys.events import QolsysEvent
from qolsys.exceptions import UnknownQolsysEventException
from qolsys.exceptions import UnknownQolsysSensorException
from qolsys.utils import LoggerCallback


LOGGER = logging.getLogger(__name__)

EventCallback = Callable[[QolsysEvent], Awaitable[None]]
ConnectionCallback = Callable[[], Awaitable[None]]


class QolsysSocket(object):

    # After a line that cannot be parsed, a second one within this many
    # seconds makes the listener reconnect instead of asking for a summary
    RESYNC_WINDOW = 60

    def __init__(self, hostname: str, port: Optional[int] = None,
                 token: Optional[str] = None,
                 logger: Optional[logging.Logger] = None,
                 callback: Optional[EventCallback] = None,
                 connected_callback: Optional[ConnectionCallback] = None,
                 disconnected_callback: Optional[ConnectionCallback] = None,
                 keep_alive: Optional[int] = None) -> None:
        self._hostname = hostname
        self._port = port or 12345
        self._token = token or ''

        self._logger = logger or LOGGER
        self._callback = callback or LoggerCallback()
        self._connected_callback = connected_callback or LoggerCallback('Connected callback')
        self._disconnected_callback = disconnected_callback or LoggerCallback('Disconnected callback')
        self._keep_alive = keep_alive or 60 * 4  # 4mn, since the panel generally timeouts at 5mn

        self._writer = None
        self._listen = False
        self._resync_requested_at = None

    def create_tasks(self, event_loop):
        return {
            'listen': event_loop.create_task(self.listen()),
            'keep_alive': event_loop.create_task(self.keep_alive()),
        }

    async def send(self, action: QolsysAction):
        if self._writer is None:
            raise Exception('No writer')

        # Never log `with_token()`: it holds the panel token and user code
        self._logger.debug(f'Sending: {action.redacted}')
        self._writer.write(action.with_token(self._token).encode())
        await self._writer.drain()

    async def keep_alive(self):
        while 'we need to keep the connection alive':
            writer = self._writer
            if writer is not None:
                try:
                    self._logger.debug('Sending keep-alive')
                    writer.write('\n'.encode())
                    await writer.drain()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Never let a failed keep-alive end this task: the
                    # listener notices the broken connection and reconnects.
                    self._logger.warning('keep-alive failed; waiting for the '
                                         'listener to reconnect', exc_info=True)
            await asyncio.sleep(self._keep_alive)

    def _enable_tcp_keepalive(self, writer, idle=60, interval=15, count=4):
        # Detect a silently dropped panel (Wi-Fi loss, reboot without FIN)
        # in about idle + interval * count seconds instead of the kernel
        # default of 15+ minutes, so the listener reconnects promptly.
        sock = writer.get_extra_info('socket')
        if sock is None:
            return
        try:
            sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_KEEPALIVE, 1)
            for name, value in (('TCP_KEEPIDLE', idle),
                                ('TCP_KEEPINTVL', interval),
                                ('TCP_KEEPCNT', count)):
                if hasattr(_socket, name):
                    sock.setsockopt(_socket.IPPROTO_TCP,
                                    getattr(_socket, name), value)
            self._logger.debug('TCP keep-alive enabled '
                               f'(idle={idle}s interval={interval}s count={count})')
        except OSError:
            self._logger.warning('unable to enable TCP keep-alive',
                                 exc_info=True)

    async def _resync_after_unparsable_line(self):
        # The line we could not read may have carried a state change, so the
        # state can't be trusted any more. Reconnecting would fix that (the
        # panel sends a full summary on each connection) but also marks every
        # entity unavailable, so first just ask for a summary. If lines keep
        # failing (the summary itself, say), reconnect as before: entities
        # then show as unavailable instead of keeping stale values.
        now = time.monotonic()
        if (self._resync_requested_at is not None and
                now - self._resync_requested_at < self.RESYNC_WINDOW):
            raise RuntimeError('Repeated data that cannot be parsed from '
                               'the panel; reconnecting')

        self._resync_requested_at = now
        self._logger.info('Requesting a full summary from the panel to '
                          'resynchronize the state')
        await self.send(QolsysActionInfo())

    async def _handle_line(self, raw_line: bytes):
        # A line that cannot be parsed is logged and the state resynced
        # (see _resync_after_unparsable_line); letting the error reach
        # listen() right away would drop the panel connection and mark every
        # entity unavailable because of a single odd message
        try:
            line = raw_line.decode().rstrip('\n')
        except UnicodeDecodeError:
            self._logger.warning(f'Data is not valid UTF-8: {raw_line!r}')
            await self._resync_after_unparsable_line()
            return

        self._logger.debug(f"Data received (len: {len(line)}): {line}")

        if line == 'ACK':
            # This is an ACK to a command we sent, we can ignore
            self._logger.debug('ACK - ignoring.')
            return

        try:
            # We try to parse the event to one of our event classes
            event = QolsysEvent.from_json(line)
        except json.decoder.JSONDecodeError:
            self._logger.debug(f'Data is not JSON: {line}')
            return
        except UnknownQolsysEventException:
            self._logger.debug(f'Unknown Qolsys event: {line}')
            return
        except UnknownQolsysSensorException:
            self._logger.debug(f'Unknown sensor in Qolsys event: {line}')
            return
        except Exception:
            self._logger.exception(f'Unable to parse Qolsys event: {line}')
            await self._resync_after_unparsable_line()
            return

        try:
            await self._callback(event)
        except Exception:
            self._logger.exception(f'Error calling callback for event: {line}')

    @staticmethod
    def _ssl_context() -> ssl.SSLContext:
        # The panel serves a self-signed certificate with no usable
        # hostname, so it can be neither verified nor matched: verification
        # has to be off for the connection to work at all. The link is
        # encrypted but not authenticated, so a machine able to get between
        # the gateway and the panel on the LAN could read the panel token
        # and user codes. Python 3.10+ still requires TLS 1.2 or later with
        # PROTOCOL_TLS_CLIENT.
        context = ssl.SSLContext(protocol=ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    async def listen(self):
        context = self._ssl_context()
        server = (self._hostname, self._port)

        self._listen = True
        delay_reconnect = 0
        while self._listen:
            writer = None
            try:
                self._logger.info('Establishing connection to '
                                  f'{server[0]}:{server[1]}')
                reader, writer = await asyncio.open_connection(
                    *server, ssl=context, server_hostname='')
                self._writer = writer
                self._resync_requested_at = None
                self._enable_tcp_keepalive(writer)

                await self.send(QolsysActionInfo())
                await self._connected_callback()

                delay_reconnect = 0
                while 'there is content to read':
                    line = await reader.readline()
                    if not line:
                        self._logger.info('Connection closed by the panel, exiting to reset the connection')
                        delay_reconnect = 1
                        break

                    await self._handle_line(line)
            except asyncio.CancelledError:
                self._listen = False
                self._logger.info('listening cancelled')
            except Exception:
                delay_reconnect = min(delay_reconnect * 2 or 1, 60)
                self._logger.exception('error while listening')
            finally:
                self._writer = None

                # An error raised here would leave the loop and end the
                # listener for good, so no reconnection would ever happen
                try:
                    await self._disconnected_callback()
                except Exception:
                    self._logger.exception('error in disconnected callback')

                if writer:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        self._logger.exception(
                            'unable to wait for writer to '
                            'be fully closed; this might not be an issue if '
                            'the connection was closed on the other side')

            if self._listen and delay_reconnect:
                self._logger.info(f'sleeping {delay_reconnect} second(s) before reconnecting')
                await asyncio.sleep(delay_reconnect)
