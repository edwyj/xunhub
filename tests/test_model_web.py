"""Pages ship the model settings assets; the panel itself is verified by node --check."""
import tempfile
import unittest

from fastapi.testclient import TestClient

from xunhub.app import create_app


class ModelPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(data_dir=self.tmp.name),
                                 base_url='http://127.0.0.1:8767')

    def tearDown(self):
        self.tmp.cleanup()

    def test_both_pages_include_the_panel_assets(self):
        for path in ('/', '/inbox'):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn('model-settings.js', page.text)
            self.assertIn('open-model-settings', page.text)

    def test_settings_api_is_reachable(self):
        body = self.client.get('/api/model/settings').json()
        self.assertIn('settings', body)
        self.assertIn('state', body)


if __name__ == '__main__':
    unittest.main()
