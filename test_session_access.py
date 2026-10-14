import json
import threading
import unittest
from functools import partial
from http.client import HTTPConnection
from types import SimpleNamespace

from twin_server import Handler, StudioServer


class SessionAccessTests(unittest.TestCase):
    def test_only_the_studio_page_receives_the_token(self):
        # No serial controller, hardware queue, voice process or browser is created in this test.
        studio = SimpleNamespace(snapshot={'enabled': [False]*8}, last_client=0)
        server = StudioServer(('127.0.0.1', 0), partial(Handler, studio=studio, token='test-secret'))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        port = server.server_address[1]
        origin = f'http://127.0.0.1:{port}'

        def request(method, path, headers=None, host=None):
            connection = HTTPConnection('127.0.0.1', port, timeout=3)
            try:
                connection.putrequest(method, path, skip_host=True)
                connection.putheader('Host', host or f'127.0.0.1:{port}')
                for name, value in (headers or {}).items():
                    connection.putheader(name, value)
                connection.putheader('Content-Length', '0')
                connection.endheaders()
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        try:
            self.assertEqual(request('GET', '/api/state')[0], 403)
            # No Origin (non-browser), another site, or a rebound host name: refused.
            self.assertEqual(request('POST', '/api/session')[0], 403)
            self.assertEqual(request('POST', '/api/session', {'Origin': 'https://example.com'})[0], 403)
            self.assertEqual(request('POST', '/api/session', {'Origin': 'http://evil.test:%d' % port},
                                     host='evil.test:%d' % port)[0], 403)
            status, session = request('POST', '/api/session', {'Origin': origin})
            self.assertEqual((status, session['token']), (200, 'test-secret'))
            status, state = request('GET', '/api/state', {'X-Studio-Token': session['token']})
            self.assertEqual(status, 200)
            self.assertEqual(state['enabled'], [False]*8)
            # The old pairing routes are gone.
            self.assertEqual(request('POST', '/api/pair', {'Origin': origin})[0], 403)
            self.assertEqual(request('POST', '/api/pairing-code', {'X-Studio-Token': 'test-secret'})[0], 404)
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == '__main__':
    unittest.main()
