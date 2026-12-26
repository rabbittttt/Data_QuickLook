import json
import sqlite3
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, urljoin
import re

import server


class PortalPrefixTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        web = root / 'web'
        web.mkdir()
        (web / 'index.html').write_text(
            '<head><link href="style.css" rel="stylesheet"></head>', encoding='utf-8')
        (web / 'style.css').write_bytes(b'body{}')
        self.patch_value('ROOT', root)
        self.patch_value('PUBLIC_PREFIX', '/quicklook/')
        self.patch_value('PUBLIC_ORIGIN', 'https://planhub.example')
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_port

    def patch_value(self, name, value):
        setting = patch.object(server, name, value)
        setting.start()
        self.addCleanup(setting.stop)

    def request(self, path, *, origin=None, host='127.0.0.1:4173', method='GET', headers=None, body=None):
        request_headers = {'Host': host, **(headers or {})}
        if origin is not None:
            request_headers['Origin'] = origin
        if method == 'POST':
            request_headers['Content-Type'] = 'application/json'
            body = '{}' if body is None else body
        connection = HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_portal_headers_and_invalid_sheet_coordinates(self):
        for path in ('/quicklook/', '/quicklook/style.css', '/quicklook/healthz'):
            status, headers, _ = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(headers['Referrer-Policy'], 'no-referrer')
            self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
            if path.endswith('/'):
                self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
                self.assertNotIn('frame-ancestors', headers['Content-Security-Policy'])
        with patch.object(server, 'workbook_files', return_value={'A': Path('sample.xlsx')}):
            for key in ('start', 'column'):
                status, _, body = self.request(f'/quicklook/api/sheet?id=A&{key}=1.5')
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)['error'], '行号和列号必须为正整数')

    def test_prefixed_and_stripped_requests_share_versioned_assets(self):
        status, headers, _ = self.request('/quicklook?mode=test')
        self.assertEqual((status, headers['Location']), (307, 'quicklook/?mode=test'))
        status, headers, page = self.request('/quicklook/')
        self.assertEqual(status, 200)
        self.assertNotIn(b'quicklook-base', page)
        self.assertIn(b'href="style.css?v=', page)
        self.assertEqual(self.request('/')[2], page)
        self.assertEqual(self.request('/quicklook/', headers={'If-None-Match': headers['ETag']})[0], 304)
        for path in ('/quicklook/style.css', '/style.css'):
            self.assertEqual(self.request(path)[2], b'body{}')

    def test_links_and_redirects_stay_below_an_outer_gateway_path(self):
        # HIMA serves each app below /hima-apps/<key>/; only that path carries its session.
        outer = 'http://planhub.example/hima-apps/abc/quicklook/'
        _, _, page = self.request('/quicklook/')
        links = re.findall(rb'(?:src|href)="([^"]+)"', page)
        self.assertTrue(links)
        for link in links:
            self.assertTrue(urljoin(outer, link.decode()).startswith(outer), link)
        (Path(server.ROOT) / 'web' / 'vendor').mkdir()
        status, headers, _ = self.request('/quicklook/vendor')
        self.assertEqual(status, 307)
        self.assertEqual(urljoin('http://planhub.example/hima-apps/abc/quicklook/vendor', headers['Location']),
                         outer + 'vendor/')
        _, headers, _ = self.request('/quicklook')
        self.assertEqual(urljoin('http://planhub.example/hima-apps/abc/quicklook', headers['Location']), outer)

    def test_generic_api_mount_preserves_query_and_supports_health(self):
        self.patch_value('data', lambda dataset_id: {'id': dataset_id})
        for mount in ('', '/quicklook'):
            status, _, body = self.request(mount + '/api/table?id=' + quote('订单&1'))
            self.assertEqual((status, json.loads(body)), (200, {'id': '订单&1'}))
            status, _, body = self.request(mount + '/healthz')
            self.assertEqual((status, json.loads(body)), (200, {'ok': True, 'app': 'quicklook'}))
            self.assertEqual(self.request(mount + '/api/not-registered')[0], 404)

    def test_post_preserves_origin_check_at_both_mounts(self):
        self.patch_value('request_sync', lambda **_kw: None)
        for mount in ('', '/quicklook'):
            endpoint = mount + '/api/sync'
            self.assertEqual(self.request(endpoint, method='POST', origin='http://127.0.0.1:4173')[0], 200)
            self.assertEqual(self.request(endpoint, method='POST', origin='https://planhub.example')[0], 200)
            self.assertEqual(self.request(endpoint, method='POST', origin='https://other.example',
                                          headers={'X-Forwarded-Host': 'other.example',
                                                   'X-Forwarded-Proto': 'https'})[0], 403)

    def test_host_allows_configured_portal_and_loopback(self):
        self.patch_value('request_sync', lambda **_kw: None)
        for host in ('planhub.example', 'localhost:9473', '[::1]:9473'):
            self.assertEqual(self.request('/quicklook/', host=host, method='HEAD')[0], 200)
        self.assertEqual(self.request('/quicklook/api/sync', host='planhub.example', method='POST',
                                      origin='https://planhub.example')[0], 200)
        self.assertEqual(self.request('/quicklook/api/sync', host='planhub.example', method='POST',
                                      origin='http://planhub.example')[0], 403)
        self.assertEqual(self.request('/quicklook/', host='other.example')[0], 403)
        self.assertEqual(self.request('/quicklook/api/sync', host='other.example', method='POST',
                                      origin='http://other.example')[0], 403)

    def test_api_errors_keep_internal_details_in_logs(self):
        def fail(_):
            raise sqlite3.OperationalError('private database location')

        self.patch_value('data', fail)
        status, _, body = self.request('/quicklook/api/table?id=sales')
        self.assertEqual(status, 500)
        self.assertNotIn(b'private database location', body)
        self.assertEqual(self.request('/quicklook/api/table')[0], 400)
        self.assertEqual(self.request('/quicklook/api/sync', method='POST', body='[]')[0], 400)
        self.assertEqual(self.request('/quicklook/api/sync', method='POST', body='{broken')[0], 400)
        self.assertEqual(self.request('/quicklook/api/sync', method='POST', body=' ' * 65537)[0], 413)
        self.patch_value('catalog', lambda: [])
        self.assertEqual(self.request('/quicklook/api/raw?id=old')[0], 404)
