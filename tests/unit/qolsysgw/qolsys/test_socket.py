import json
import unittest

import tests.unit.qolsysgw.qolsys.testenv  # noqa: F401

from qolsys.actions import QolsysActionDisarm
from qolsys.socket import QolsysSocket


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
