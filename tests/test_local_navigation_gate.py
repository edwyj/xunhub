"""Permit only the public UI document when entering from another website."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from xunhub.app import create_app
from xunhub.config import Settings


NAVIGATION = {'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate',
              'Sec-Fetch-Dest': 'document'}


class LocalNavigationGateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), Settings())
        self.client = TestClient(self.app, base_url='http://127.0.0.1:8765')

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def test_cross_site_top_level_root_get_returns_ui_html(self):
        response = self.client.get('/', headers=NAVIGATION)
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/html', response.headers['content-type'])
        self.assertIn('XunHub', response.text)
        self.assertIn('<html', response.text.lower())

    def test_matching_origin_is_still_allowed_for_root_navigation(self):
        response = self.client.get('/', headers={**NAVIGATION, 'Origin': 'http://127.0.0.1:8765'})
        self.assertEqual(response.status_code, 200)

    def test_other_destinations_methods_and_routes_remain_blocked(self):
        cases = [
            ('GET', '/', {'Sec-Fetch-Site': 'cross-site'}),
            ('GET', '/', {**NAVIGATION, 'Sec-Fetch-Mode': 'cors'}),
            ('GET', '/', {**NAVIGATION, 'Sec-Fetch-Mode': 'no-cors'}),
            ('GET', '/', {**NAVIGATION, 'Sec-Fetch-Mode': 'same-origin'}),
            ('GET', '/', {**NAVIGATION, 'Sec-Fetch-Dest': 'iframe'}),
            ('GET', '/', {**NAVIGATION, 'Sec-Fetch-Dest': 'empty'}),
            ('GET', '/api/health', NAVIGATION),
            ('GET', '/api/inbox', NAVIGATION),
            ('GET', '/api/reminders', NAVIGATION),
            ('GET', '/api/sources', NAVIGATION),
            ('GET', '/assets/app.js', NAVIGATION),
            ('POST', '/', NAVIGATION),
            ('POST', '/api/demo', NAVIGATION),
            ('PUT', '/', NAVIGATION),
            ('PATCH', '/', NAVIGATION),
            ('DELETE', '/', NAVIGATION),
            ('HEAD', '/', NAVIGATION),
        ]
        for method, path, headers in cases:
            with self.subTest(method=method, path=path, headers=headers):
                self.assertEqual(self.client.request(method, path, headers=headers).status_code, 403)
        self.assertEqual(self.app.state.store.message_count(), 0)

    def test_foreign_origin_remains_blocked_even_for_top_level_root(self):
        for origin in ('https://foreign.example', 'http://127.0.0.1:9999', 'null'):
            with self.subTest(origin=origin):
                response = self.client.get('/', headers={**NAVIGATION, 'Origin': origin})
                self.assertEqual(response.status_code, 403)

    def test_navigation_exception_does_not_bypass_local_host_gate(self):
        response = self.client.get('/', headers={**NAVIGATION, 'Host': 'foreign.example:8765'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get('/', headers={'Host': 'foreign.example:8765'}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
