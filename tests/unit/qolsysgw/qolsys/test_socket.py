import asyncio
import contextlib
import json
import os
import ssl
import unittest

import tests.unit.qolsysgw.qolsys.testenv  # noqa: F401
from testutils.mock_panel import CERTS_DIR

from qolsys.actions import QolsysActionDisarm
from qolsys.events import QolsysEventArming
from qolsys.socket import QolsysSocket


_TIMEOUT = 10

ARMING_EVENT = json.dumps({
    'event': 'ARMING',
    'arming_type': 'ARM_STAY',
    'partition_id': 0,
    'version': 1,
    'requestID': 'test',
})


class _TlsPanel(object):
    """Minimal TLS server standing in for the panel.

    Unlike testutils.mock_panel.PanelServer, it accepts any number of
    connections, so reconnections can be observed.
    """

    async def start(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(
            os.path.join(CERTS_DIR, 'mock-panel-server.crt'),
            os.path.join(CERTS_DIR, 'mock-panel-server.key'),
        )
        self.connections = asyncio.Queue()
        self._writers = []
        self._server = await asyncio.start_server(
            self._on_client, '127.0.0.1', 0, ssl=ctx)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _on_client(self, reader, writer):
        self._writers.append(writer)
        await self.connections.put((reader, writer))

    async def next_connection(self):
        reader, writer = await asyncio.wait_for(self.connections.get(),
                                                _TIMEOUT)
        # The gateway always starts by requesting the INFO summary; actions
        # are not newline-terminated, hence read() rather than readline()
        await asyncio.wait_for(reader.read(4096), _TIMEOUT)
        return reader, writer

    async def stop(self):
        for writer in self._writers:
            writer.close()
        self._server.close()


class TestUnitQolsysSocketListen(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.panel = _TlsPanel()
        await self.panel.start()

        self.events = []
        self.connected = 0
        self.disconnected = 0
        self.task = None

    async def asyncTearDown(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
        if self.task is not None:
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(self.task, _TIMEOUT)
        await self.panel.stop()

    async def _on_event(self, event):
        self.events.append(event)

    async def _on_connected(self):
        self.connected += 1

    async def _on_disconnected(self):
        self.disconnected += 1

    def _start(self, **kwargs):
        callbacks = {
            'callback': self._on_event,
            'connected_callback': self._on_connected,
            'disconnected_callback': self._on_disconnected,
        }
        callbacks.update(kwargs)
        sock = QolsysSocket(hostname='127.0.0.1', port=self.panel.port,
                            token='panel-secret', **callbacks)
        self.task = asyncio.create_task(sock.listen())
        return sock

    async def _wait_for(self, predicate):
        async def poll():
            while not predicate():
                await asyncio.sleep(.01)
        await asyncio.wait_for(poll(), _TIMEOUT)

    async def _stop(self):
        self.task.cancel()
        await asyncio.wait({self.task}, timeout=_TIMEOUT)
        self.task = None

    async def test_unit_unparsable_line_resyncs_without_dropping_the_connection(self):
        malformed = {
            'JSON, but not an object': b'[]\n',
            'INFO without info_type': b'{"event": "INFO"}\n',
            'ZONE_EVENT without zone_event_type': b'{"event": "ZONE_EVENT"}\n',
            'not UTF-8': b'\xff\xfe\n',
        }
        for case, line in malformed.items():
            with self.subTest(case):
                self.events.clear()
                self.connected = self.disconnected = 0
                self._start()
                reader, writer = await self.panel.next_connection()

                with self.assertLogs('qolsys.socket', level='WARNING'):
                    writer.write(line)
                    writer.write(f'{ARMING_EVENT}\n'.encode())
                    await writer.drain()

                    # The panel is asked for a fresh summary, as reconnecting
                    # would do, but the connection stays up
                    request = await asyncio.wait_for(reader.read(4096), _TIMEOUT)
                    self.assertEqual('INFO', json.loads(request)['action'])

                    # The valid event that follows is still processed
                    await self._wait_for(lambda: self.events)

                self.assertIsInstance(self.events[0], QolsysEventArming)
                self.assertEqual(0, self.disconnected)
                self.assertEqual(1, self.connected)
                self.assertTrue(self.panel.connections.empty())

                await self._stop()

    async def test_unit_repeated_unparsable_lines_reconnect(self):
        # If a resync does not help (e.g. the summary itself cannot be
        # parsed), fall back to reconnecting, so that entities show as
        # unavailable rather than keeping values that can't be trusted
        self._start()
        _, writer = await self.panel.next_connection()

        with self.assertLogs('qolsys.socket', level='ERROR'):
            writer.write(b'[]\n')
            writer.write(b'{"event": "INFO"}\n')
            await writer.drain()

            await self.panel.next_connection()

        self.assertEqual(1, self.disconnected)
        await self._wait_for(lambda: self.connected == 2)

    async def test_unit_disconnected_callback_error_does_not_stop_reconnecting(self):
        async def failing_disconnected_callback():
            self.disconnected += 1
            raise RuntimeError('disconnected callback failure')

        self._start(disconnected_callback=failing_disconnected_callback)
        _, writer = await self.panel.next_connection()

        # The panel drops the connection; the listener must come back
        with self.assertLogs('qolsys.socket', level='ERROR'):
            writer.close()
            await self.panel.next_connection()

        await self._wait_for(lambda: self.connected == 2)
        self.assertEqual(1, self.disconnected)
        self.assertFalse(self.task.done())

    async def test_unit_cancel_during_callback_stops_the_listener(self):
        callback_started = asyncio.Event()

        async def slow_callback(event):
            callback_started.set()
            await asyncio.sleep(3600)

        self._start(callback=slow_callback)
        _, writer = await self.panel.next_connection()

        writer.write(f'{ARMING_EVENT}\n'.encode())
        await writer.drain()
        await asyncio.wait_for(callback_started.wait(), _TIMEOUT)

        # Cancelling (what AppDaemon does on app reload/terminate) must end
        # the task, not be swallowed as a callback error
        self.task.cancel()
        done, _ = await asyncio.wait({self.task}, timeout=_TIMEOUT)

        self.assertIn(self.task, done)
        self.assertEqual(1, self.disconnected)


class _FakeWriter(object):
    def __init__(self):
        self.data = b''

    def write(self, data):
        self.data += data

    async def drain(self):
        pass


class TestUnitQolsysSocketSend(unittest.IsolatedAsyncioTestCase):

    async def test_unit_send_does_not_log_token_or_user_code(self):
        sock = QolsysSocket(hostname='localhost', token='panel-secret')
        writer = _FakeWriter()
        sock._writer = writer

        with self.assertLogs('qolsys.socket', level='DEBUG') as logs:
            await sock.send(QolsysActionDisarm(partition_id=0,
                                               panel_code='4242'))

        output = '\n'.join(logs.output)
        self.assertIn('Sending:', output)
        self.assertNotIn('panel-secret', output)
        self.assertNotIn('4242', output)

        # The panel itself still receives the real values
        sent = json.loads(writer.data.decode())
        self.assertEqual('panel-secret', sent['token'])
        self.assertEqual('4242', sent['usercode'])


if __name__ == '__main__':
    unittest.main()
