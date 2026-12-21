"""Verify ordinary browser revalidation against disposable static files."""
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import server


class ResourceLinks(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.urls = {}
        self.feed(body.decode('utf-8'))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'link':
            self.urls[attrs['rel']] = attrs['href']
        elif tag in ('img', 'script'):
            self.urls[tag] = attrs['src']


class QuietHandler(server.Handler):
    def log_message(self, *_args):
        pass


class StaticCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.web = root / 'web'
        self.web.mkdir()
        (self.web / 'index.html').write_text(
            '<link rel="icon" href="favicon.svg?v=old">'
            '<link rel="stylesheet" href="style.css">'
            '<script src="app.js?v=old"></script>'
            '<img src="favicon.svg?v=old" alt="">', encoding='utf-8')
        for name, body in {'favicon.svg': b'<svg>111</svg>',
                           'style.css': b'body{color:#111}',
                           'app.js': b'var version=111;'}.items():
            (self.web / name).write_bytes(body)
        root_patch = patch.object(server, 'ROOT', root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler)
        self.worker = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.worker.join(timeout=5)

    def request(self, path, headers=None, method='GET'):
        connection = HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            connection.request(method, path, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def post_json(self, path, payload):
        connection = HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            connection.request('POST', path, json.dumps(payload), {'Content-Type': 'application/json'})
            return connection.getresponse().status
        finally:
            connection.close()

    def test_unchanged_page_and_assets_revalidate_without_downloading_again(self):
        status, headers, body = self.request('/')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-cache')
        links = ResourceLinks(body).urls
        self.assertEqual(links['icon'], links['img'])
        self.assertEqual(self.request('/index.html')[2], body)
        for path in ['/', *['/' + url for url in links.values()]]:
            with self.subTest(path=path):
                status, headers, _ = self.request(path)
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-cache')
                status, cached_headers, cached_body = self.request(
                    path, {'If-None-Match': headers['ETag']})
                self.assertEqual(status, 304)
                self.assertEqual(cached_headers['ETag'], headers['ETag'])
                self.assertEqual(cached_headers['Cache-Control'], 'no-cache')
                self.assertEqual(cached_body, b'')

    def test_changed_bytes_refresh_page_and_assets_even_with_identical_file_metadata(self):
        for name, link in [('favicon.svg', 'icon'), ('style.css', 'stylesheet'), ('app.js', 'script')]:
            with self.subTest(asset=name):
                _, page_headers, page_body = self.request('/')
                links = ResourceLinks(page_body).urls
                old_url = '/' + links[link]
                _, asset_headers, old_body = self.request(old_url)
                path = self.web / name
                before = path.stat()
                new_body = old_body.replace(b'111', b'222')
                path.write_bytes(new_body)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                self.assertEqual(path.stat().st_size, before.st_size)
                self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
                conditional = {'If-None-Match': asset_headers['ETag'],
                               'If-Modified-Since': 'Fri, 01 Jan 2100 00:00:00 GMT'}
                status, new_headers, actual = self.request(old_url, conditional)
                self.assertEqual(status, 200)
                self.assertEqual(actual, new_body)
                self.assertNotEqual(new_headers['ETag'], asset_headers['ETag'])
                status, _, new_page = self.request('/', {'If-None-Match': page_headers['ETag']})
                self.assertEqual(status, 200)
                new_links = ResourceLinks(new_page).urls
                self.assertNotEqual(new_links[link], links[link])
                self.assertEqual(new_links['icon'], new_links['img'])
                for other in ('icon', 'stylesheet', 'script'):
                    if other != link:
                        self.assertEqual(new_links[other], links[other])
                self.assertEqual(self.request('/' + new_links[link])[2], new_body)

    def test_old_timestamp_validators_cannot_hide_updates_and_head_has_no_body(self):
        for path in ('/', '/favicon.svg', '/style.css', '/app.js'):
            with self.subTest(path=path):
                status, headers, body = self.request(
                    path, {'If-Modified-Since': 'Fri, 01 Jan 2100 00:00:00 GMT'})
                self.assertEqual(status, 200)
                head_status, head_headers, head_body = self.request(path, method='HEAD')
                self.assertEqual(head_status, 200)
                self.assertEqual(head_headers['ETag'], headers['ETag'])
                self.assertEqual(int(head_headers['Content-Length']), len(body))
                self.assertEqual(head_body, b'')

    def test_page_assets_keep_browser_types_despite_wrong_windows_associations(self):
        # Windows registry associations are loaded into mimetypes and can be wrong.
        wrong = {'.css': 'text/plain', '.js': 'application/x-javascript', '.svg': 'application/octet-stream',
                 '.html': 'application/xhtml+xml'}
        for extension, kind in wrong.items():
            original = mimetypes.types_map.get(extension)
            mimetypes.add_type(kind, extension)
            self.addCleanup(lambda e=extension, o=original: mimetypes.add_type(o, e) if o else mimetypes.types_map.pop(e, None))
        expected = {'/': 'text/html; charset=utf-8', '/style.css': 'text/css',
                    '/app.js': 'text/javascript', '/favicon.svg': 'image/svg+xml'}
        for path, kind in expected.items():
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[1]['Content-Type'], kind)

    def test_diagnostic_log_records_types_missing_assets_rejections_and_associations(self):
        messages = []
        with patch.object(QuietHandler, 'log_message', lambda _self, fmt, *args: messages.append(fmt % args)):
            self.request('/style.css', {'Sec-Fetch-Dest': 'style'})
            self.request('/studio.css')
            self.request('/', {'Host': 'planhub.invalid'})
            self.request('/api/sync', {'Origin': 'http://evil.invalid', 'Content-Type': 'application/json'}, 'POST')
            self.post_json('/api/client-diagnostics', {'stylesheets': ['style.css?v=1'], 'images': []})
        log = '\n'.join(messages)
        self.assertRegex(log, r'\[diag\] static /style.css -> style.css 200 text/css 16 bytes host=127.0.0.1:\d+ dest=style')
        self.assertIn('[diag] static missing /studio.css', log)
        self.assertIn("[diag] rejected host ['planhub.invalid']", log)
        self.assertIn("[diag] rejected origin 'http://evil.invalid'", log)
        self.assertIn('[diag] client {"stylesheets": ["style.css"], "images": []}', log)
        original = mimetypes.types_map.get('.css')
        mimetypes.add_type('text/plain', '.css')
        self.addCleanup(mimetypes.add_type, original, '.css')
        lines = server.startup_diagnostics()
        self.assertIn("[diag] system file type for .css is 'text/plain'; serving text/css", lines)
        self.assertIn('[diag] missing web files: vendor/echarts.min.js', lines)
        for private_path in (self.web, server.DATA_DIR, server.sys.executable):
            self.assertNotIn(str(private_path), '\n'.join(lines))

    def test_diagnostics_and_access_logs_exclude_gateway_credentials_and_search_text(self):
        messages = []
        session = '/hima-apps/' + 'a' * 48 + '/quicklook/'
        with patch.object(QuietHandler, 'log_message', lambda _self, fmt, *args: messages.append(fmt % args)):
            self.assertEqual(self.request('/style.css?v=private-version', {
                'Referer': 'https://host.example' + session,
                'Sec-Fetch-Dest': 'private-dest',
            })[0], 200)
            self.assertEqual(self.request(session + 'missing.svg?token=private-key')[0], 404)
            self.assertEqual(self.request('/api/table?q=private-search')[0], 400)
            self.assertEqual(self.request('/?user=private-host', {'Host': 'host.example/private-host'})[0], 403)
            self.assertEqual(self.request('/api/sync?user=private-origin', {
                'Origin': 'https://host.example/private-origin', 'Content-Type': 'application/json'
            }, 'POST')[0], 403)
            self.assertEqual(self.post_json('/api/client-diagnostics', {
                'page': session, 'agent': 'private-agent', 'extra': {'token': 'private-token'},
                'stylesheets': [session + 'style.css?v=private-v', 'style.css#private-fragment', 'private-style.css'],
                'images': ['https://host.example/private/favicon.svg?entry=private-logo', {'src': 'private-field'}],
                'embedded': True,
            }), 200)
            self.assertEqual(self.post_json('/api/client-diagnostics', {
                'stylesheets': 'private-string', 'images': None, 'embedded': 'private-bool',
            }), 200)
        log = '\n'.join(messages)
        for value in ('private', 'hima-apps', 'a' * 48, str(self.web)):
            self.assertNotIn(value, log)
        self.assertIn('"GET /api/table" 400', log)
        self.assertIn('[diag] static missing /[other]', log)
        self.assertIn('[diag] client {"stylesheets": ["style.css", "other"], "images": ["favicon.svg"], "embedded": true}', log)
        self.assertIn('[diag] client {"stylesheets": [], "images": []}', log)

    def test_missing_assets_stay_404_and_api_responses_remain_uncacheable(self):
        self.assertEqual(self.request('/missing.svg')[0], 404)
        status, headers, _ = self.request('/api/not-a-real-endpoint')
        self.assertEqual(status, 404)
        self.assertEqual(headers['Cache-Control'], 'no-store')


if __name__ == '__main__':
    unittest.main()
