"""Install metadata, privacy headers, deployment contents and content revisions."""
import hashlib
import io
import re
from contextlib import closing
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import uuid4
import json
import os
import time
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from requests import Response
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_tasks import app_module
from modules.pwa import PUBLIC_FILES, MAX_CACHE_BYTES, WORKER_SCRIPTS, build_config
from deploy import package_release
from modules.association import manager_bridge, web_push

ROOT = Path(__file__).resolve().parents[1]


class TestPWA(unittest.TestCase):
    def test_public_metadata_never_sets_a_session_or_requires_password_change(self):
        for client in (app_module.app.test_client(), app_module.app.test_client()):
            for path, mime in (('/manifest.webmanifest', 'application/manifest+json'), ('/sw.js', 'text/javascript')):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.mimetype, mime)
                    self.assertEqual(response.headers['Cache-Control'], 'no-cache')
                    self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                    self.assertNotIn('Set-Cookie', response.headers)
                    self.assertNotIn('X-CSRF-Token', response.headers)
        client = app_module.app.test_client()
        client.auto_onboard = False
        # Use the existing initial-password gate, not a fabricated session key.
        admin = app_module.app.test_client()
        admin.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})
        from uuid import uuid4
        username = 'pwa_gate_' + uuid4().hex[:12]
        admin.post('/api/member', json={'name': 'PWA gate', 'username': username, 'password': 'pwa-initial-password'})
        client.post('/login', json={'username': username, 'password': 'pwa-initial-password'})
        self.assertEqual(client.get('/tasks').status_code, 302)
        self.assertEqual(client.get('/sw.js').headers['Service-Worker-Allowed'], '/')

    def test_install_bundle_serves_only_verified_public_bytes(self):
        app = app_module.app
        bundle = app.extensions['pwa']
        version = bundle['version']
        client = app.test_client()
        for path, item in bundle['resources'].items():
            name = path.removeprefix('/static/')
            with self.subTest(path=path):
                response = client.get(f'/pwa/resources/{version}/{name}')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, item['type'])
                self.assertIn('immutable', response.headers['Cache-Control'])
                self.assertEqual(len(response.data), item['size'])
                self.assertEqual(hashlib.sha256(response.data).hexdigest(), item['sha256'])
                for header in ('Set-Cookie', 'X-CSRF-Token', 'Vary'):
                    self.assertNotIn(header, response.headers)
        self.assertEqual(client.get(f'/pwa/resources/{version}/avatars/private.png').status_code, 404)
        self.assertEqual(client.get('/pwa/resources/old/pwa.js').status_code, 404)
        with patch.dict(app.config, PWA_ENABLED=False):
            self.assertEqual(client.get(f'/pwa/resources/{version}/pwa.js').status_code, 404)

    def test_manifest_and_real_icons_are_same_origin_with_safe_mask(self):
        data = app_module.app.test_client().get('/manifest.webmanifest').get_json()
        # Flask recognizes application/*+json.
        self.assertEqual((data['id'], data['start_url'], data['scope'], data['display']), ('/', '/', '/', 'standalone'))
        self.assertEqual(data['name'], '巡天御风管理系统')
        self.assertEqual([i['sizes'] for i in data['icons']], ['192x192', '512x512', '512x512'])
        for icon in data['icons']:
            with app_module.app.test_client().get(icon['src']) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, 'image/png')
                image = Image.open(io.BytesIO(response.data)).convert('RGB')
            self.assertEqual(image.size, tuple(map(int, icon['sizes'].split('x'))))
            if icon['purpose'] == 'maskable':
                background = image.getpixel((0, 0))
                for y in range(512):
                    for x in range(512):
                        if image.getpixel((x, y)) != background:
                            self.assertLessEqual((x - 255.5) ** 2 + (y - 255.5) ** 2, (512 * .4) ** 2)

    def test_every_shell_has_pwa_links_and_private_responses_stay_no_store(self):
        client = app_module.app.test_client()
        self.assertEqual(client.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'}).status_code, 200)
        for path in ('/', '/tasks', '/account', '/assets', '/members', '/manage', '/funds/', '/invoices/',
                     '/discussions', '/updates', '/admin/security', '/missing-pwa-page',
                     '/association/', '/association/profile.html', '/association/rewards.html'):
            response = client.get(path)
            self.assertIn('rel="manifest" href="/manifest.webmanifest"', response.text, path)
            self.assertIn('/static/pwa.js?v=', response.text, path)
            self.assertEqual(response.headers['Cache-Control'], 'no-store', path)
        self.assertIn('rel="manifest"', app_module.app.test_client().get('/login').text)
        for path in ('/api/data', '/api/account/preferences', '/api/csrf', '/invoices/api/invoices'):
            self.assertEqual(client.get(path).headers['Cache-Control'], 'no-store', path)
        self.assertEqual(client.post('/api/account/preferences', json={'theme': 'dark'},
                                     headers={'X-CSRF-Token': 'bad'}).status_code, 403)
        client.post('/logout')
        self.assertIn(client.get('/tasks').status_code, (302, 401))
        self.assertEqual(client.get('/api/data').status_code, 401)

    def test_ui_files_and_their_dependencies_use_byte_stable_urls(self):
        client = app_module.app.test_client()
        client.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})

        def cached(url):
            with client.get(url) as response:
                self.assertEqual(response.status_code, 200, url)
                self.assertRegex(url, r'\?v=[0-9a-f]{64}$')
                self.assertEqual(url.rsplit('=', 1)[1], hashlib.sha256(response.data).hexdigest())
                self.assertEqual(response.cache_control.max_age, 365 * 24 * 60 * 60)
                self.assertTrue(response.cache_control.immutable)
                self.assertFalse({'Cookie', 'Authorization'} & set(response.vary))
                self.assertNotIn('Set-Cookie', response.headers)
                self.assertNotIn('X-CSRF-Token', response.headers)
                return response.data.decode() if response.mimetype.startswith('text/') else None

        for page, path, dependency in (
            ('/', '/static/themes.css', 'theme-assets/xueli-atlas.webp'),
            ('/assets', '/static/asset-camera.js', 'asset-zxing-worker.js'),
            ('/funds/', '/vendor/bootstrap-icons/bootstrap-icons.min.css', 'fonts/bootstrap-icons.woff2'),
            ('/association/', 'tavern.css', 'assets/tavern.webp'),
        ):
            html = client.get(page).text
            reference = re.search(re.escape(path) + r'\?v=[0-9a-f]+', html)[0]
            url = urljoin(page, reference)
            source = cached(url)
            subresource = re.search(re.escape(dependency) + r'\?v=[0-9a-f]+', source)[0]
            cached(urljoin(url, subresource))
            unpinned = client.get(url.split('?')[0] + '?v=stale')
            self.assertTrue(unpinned.cache_control.no_cache)
            self.assertFalse(unpinned.cache_control.immutable)
            unpinned.close()

        for path in ('/sw.js', '/manifest.webmanifest'):
            current = client.get(path)
            self.assertEqual(client.get(path, headers={'If-None-Match': current.headers['ETag']}).status_code, 304)

    def test_workflow_shortcuts_and_share_target(self):
        client = app_module.app.test_client()
        manifest = client.get('/manifest.webmanifest').get_json()
        self.assertIn({'name': '扫一扫', 'url': '/assets?scan=1'}, manifest['shortcuts'])
        self.assertIn({'name': '我的委托', 'url': '/association/profile.html?view=tasks'}, manifest['shortcuts'])
        self.assertEqual(manifest['share_target']['action'], '/pwa/share')
        self.assertEqual(manifest['share_target']['params']['files'][0]['name'], 'images')
        response = client.post('/pwa/share', data={'images': (io.BytesIO(b'never saved'), 'picture.png')})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['Location'], '/association/?shared-picture=unavailable')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertNotIn('Set-Cookie', response.headers)
        for path in ('/assets?scan=1', '/assets?scan=receive', '/assets?stocktake=5',
                     '/association/profile.html?view=tasks', '/association/?view=deliveries',
                     '/association/?shared-picture=unavailable'):
            self.assertEqual(app_module.task_login_destination(path), path)
        self.assertEqual(app_module.task_login_destination('/assets?scan=1&next=https://example.test'), '/')
        self.assertEqual(app_module.task_login_destination('/association/?shared-picture=https://example.test'), '/')

    def test_device_account_metadata_tracks_the_live_session(self):
        client = app_module.app.test_client()
        self.assertEqual(client.get('/pwa/device-account').get_json(), {'owner': None, 'assets': False})
        response = client.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})
        self.assertEqual(response.status_code, 200)
        response = client.get('/pwa/device-account')
        owner = response.get_json()['owner']
        self.assertRegex(owner, '^[a-f0-9]{64}$')
        self.assertTrue(response.get_json()['assets'])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        for path in ('/tasks', '/association/', '/association/profile.html'):
            shell = client.get(path)
            self.assertIn(f'name="xtyf-pwa-owner" content="{owner}"', shell.text)
            self.assertEqual(shell.headers['Cache-Control'], 'no-store')
        self.assertIsNone(app_module.app.test_client().get('/pwa/device-account').get_json()['owner'])
        csrf = response.headers['X-CSRF-Token']
        self.assertEqual(client.post('/logout', headers={'X-CSRF-Token': csrf}).status_code, 302)
        self.assertIsNone(client.get('/pwa/device-account').get_json()['owner'])

    def test_allowlist_is_bounded_and_changes_in_assets_or_worker_change_version(self):
        config, _ = build_config(ROOT)
        self.assertLessEqual(sum(item['size'] for item in config['resources'].values()), MAX_CACHE_BYTES)
        self.assertEqual(set(config['resources']), {'/static/' + name for name in PUBLIC_FILES})
        self.assertIn('/static/asset-camera.js', config['resources'])
        self.assertIn('/static/vendor/asset-tools/zxing.js', config['resources'])
        self.assertNotIn('/static/assets.js', config['resources'])
        with tempfile.TemporaryDirectory() as directory:
            temporary = Path(directory)
            for name in set(PUBLIC_FILES) | set(WORKER_SCRIPTS):
                target = temporary / 'static' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / 'static' / name, target)
            self.assertEqual(build_config(temporary)[0], config)
            with (temporary / 'static/pwa.css').open('ab') as stream:
                stream.write(b'\n/* changed deployment */')
            changed = build_config(temporary)[0]['version']
            self.assertNotEqual(changed, config['version'])
            with (temporary / 'static/pwa/sw.js').open('ab') as stream:
                stream.write(b'\n/* changed policy */')
            self.assertNotEqual(changed, build_config(temporary)[0]['version'])
            (temporary / 'static/pwa.css').write_bytes(b'x' * (512 * 1024 + 1))
            with self.assertRaisesRegex(RuntimeError, 'limit'):
                build_config(temporary)

    def test_head_source_archive_contains_every_pwa_byte_without_building_clients(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for name in package_release.PWA_REQUIRED_FILES:
                target = source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            def git(*args):
                return subprocess.run(['git', *args], cwd=source, check=True, capture_output=True)
            git('init')
            git('config', 'core.autocrlf', 'false')
            git('add', '.')
            git('-c', 'user.name=PWA test', '-c', 'user.email=pwa@example.invalid', 'commit', '-m', 'public fixtures')
            with patch.object(package_release, 'ROOT', source):
                raw = package_release.archive_head('HEAD')
            with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
                for name in package_release.PWA_REQUIRED_FILES:
                    self.assertEqual(archive.extractfile(name).read(), (ROOT / name).read_bytes())

    def test_opt_in_secure_cookie_and_safe_worker_retirement(self):
        app = app_module.app
        client = app.test_client()
        for secure in (False, True):
            with patch.dict(app.config, SESSION_COOKIE_SECURE=secure):
                response = app.test_client().get('/api/csrf')
                self.assertEqual('; Secure;' in response.headers['Set-Cookie'], secure)
        with patch.dict(app.config, PWA_ENABLED=False):
            response = client.get('/sw.js')
            self.assertIn('registration.unregister()', response.text)
            self.assertIn("name.startsWith('xtyf-pwa-public-')", response.text)
            self.assertNotIn('fetch', response.text)
            self.assertNotIn('rel="manifest"', client.get('/login').text)
        worker = client.get('/sw.js').text
        self.assertNotIn('__PWA_CONFIG__', worker)
        self.assertIn(app.extensions['pwa']['version'], worker)
        self.assertIsInstance(json.loads(worker.split('const CONFIG = ', 1)[1].split(';\n', 1)[0]), dict)

    def test_push_transport_signs_and_encrypts_with_a_real_vapid_key(self):
        app = app_module.app
        key = ec.generate_private_key(ec.SECP256R1())
        receiver_key = web_push._b64(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        ))
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / 'private.pem'
            key_file.write_bytes(key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
            ))
            with patch.dict(os.environ, PROGRESS_PUSH_VAPID_KEY_FILE=str(key_file),
                            PROGRESS_PUSH_VAPID_SUBJECT='mailto:push@example.org'), patch.dict(app.config):
                web_push.load_config(app)
                settings = app.config['GUILD_PUSH']
        job = {'endpoint': 'https://fcm.googleapis.com/fcm/send/fixture', 'kind': 'test',
               'p256dh': receiver_key, 'auth': web_push._b64(bytes(16)), 'expires_at': int(time.time()) + 120}
        response = Response()
        response.status_code = 201
        with patch('requests.Session.post', autospec=True, return_value=response) as sending:
            self.assertEqual(web_push._send(job, settings), 201)
        sender, endpoint = sending.call_args.args
        self.assertEqual(endpoint, job['endpoint'])
        self.assertEqual(sender.max_redirects, 0)
        headers = {name.lower(): value for name, value in sending.call_args.kwargs['headers'].items()}
        self.assertTrue(headers.get('authorization'))
        self.assertEqual(headers['content-encoding'], 'aes128gcm')
        self.assertEqual(headers['urgency'], 'high')
        self.assertNotIn(b'{"kind"', sending.call_args.kwargs['data'])

    def test_redemption_mail_push_requires_a_single_verified_internal_admin(self):
        order = {'id': 19, 'created': 123}
        with app_module.app.app_context(), closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE members(id INTEGER PRIMARY KEY,role TEXT,is_active INTEGER,deleted_at TEXT);
                CREATE TABLE member_email(member_id INTEGER,address TEXT,verified INTEGER);
                INSERT INTO members VALUES (10,'admin',1,NULL),(11,'member',1,NULL),(12,'admin',1,NULL);
                INSERT INTO member_email VALUES
                    (10,'admin@example.com',1),(11,'member@example.com',1),(12,'unverified@example.com',0);
            """)
            with patch.object(web_push, 'get_db', return_value=db), patch.object(web_push, 'mirror_member_mail') as mirror:
                for recipient in ('member@example.com', 'unverified@example.com', 'external@example.com',
                                  'admin@example.com, member@example.com'):
                    web_push.mirror_redemption_mail(recipient, order)
                mirror.assert_not_called()
                web_push.mirror_redemption_mail('Reviewer <ADMIN@example.com>', order)
                mirror.assert_called_once_with(10, 'reward_queue', 'guild-redemption:19:123')
                mirror.reset_mock()
                db.execute("INSERT INTO member_email VALUES (11,'admin@example.com',1)")
                web_push.mirror_redemption_mail('admin@example.com', order)
                mirror.assert_not_called()

    def test_guild_push_lifecycle_and_review_isolation(self):
        app = app_module.app
        admin = app.test_client()
        admin.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})
        device = app.test_client()
        user = 'pwa_' + uuid4().hex[:16]
        with app.app_context(), closing(manager_bridge.connect()) as db, db:
            manager_bridge.server.new_user(db, user, 'guild-pwa-test-password', 'member')
        notification_path = '/association/?view=commissions'
        unauthorized = device.get(notification_path)
        self.assertEqual(unauthorized.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(unauthorized.headers['Location']).query)['next'], [notification_path])
        login = device.post('/login', json={'username': user, 'password': 'guild-pwa-test-password',
                                           'next': notification_path, 'portal': 'association'})
        self.assertEqual(login.json['redirect'], notification_path)
        url = '/association/api/push'
        self.assertEqual(app.test_client().get(url).status_code, 401)
        self.assertIsNone(device.get(url).json['public_key'])
        public = web_push._b64(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        ))
        config = {'public': public}
        suffix = uuid4().hex
        expected = 'https://fcm.googleapis.com/fcm/send/' + suffix
        request = {'action': 'enable', 'endpoint': expected, 'public_key': public,
                   'keys': {'p256dh': public, 'auth': web_push._b64(bytes(16))}}
        with patch.dict(app.config, GUILD_PUSH=config):
            self.assertEqual(device.post(url, json=dict(request, endpoint='https://fcm.googleapis.com.example.invalid/send')).status_code, 400)
            self.assertEqual(device.post(url, json=dict(request, endpoint=expected + '#fragment')).status_code, 400)
            self.assertEqual(device.post(url, json=dict(request, keys={'p256dh': 'invalid'})).status_code, 400)
            self.assertEqual(device.post(url, json=dict(request, extra='x' * 9000)).status_code, 413)
            csrf = admin.get(url).headers['X-CSRF-Token']
            self.assertEqual(admin.post(url, json=dict(request, endpoint=expected + '-admin'),
                                        headers={'X-CSRF-Token': csrf}).status_code, 200)
            self.assertEqual(admin.get(url).json['endpoint'], expected + '-admin')
            self.assertEqual(device.post(url, json=request).status_code, 200)
            self.assertEqual(device.get(url).json, {'public_key': public, 'endpoint': expected})
            other_session = app.test_client()
            other_session.post('/login', json={'username': user, 'password': 'guild-pwa-test-password'})
            self.assertIsNone(other_session.get(url).json['endpoint'])
            self.assertEqual(admin.post(url, json={'action': 'test'}).status_code, 200)
            with app.app_context(), closing(manager_bridge.connect()) as db, patch.object(web_push, '_send', return_value=201):
                self.assertTrue(web_push.deliver_one(db, config))
            self.assertEqual(admin.get(url).json['test_delivery'], {'state': 'accepted', 'code': 201})
            queued = {'state': 'queued', 'code': None}
            self.assertEqual(device.post(url, json={'action': 'test'}).json['test_delivery'], queued)
            self.assertEqual(device.get(url).json['test_delivery'], queued)
            self.assertNotIn('test_delivery', other_session.get(url).json)
            self.assertEqual(device.post(url, json={'action': 'test'}).status_code, 429)
            with app.app_context(), closing(manager_bridge.connect()) as db, patch.object(web_push, '_send', return_value=0):
                self.assertTrue(web_push.deliver_one(db, config))
            self.assertEqual(device.get(url).json['test_delivery'], {'state': 'retrying', 'code': 0})
            with app.app_context(), closing(manager_bridge.connect()) as db, db:
                db.execute("""UPDATE guild_push_outbox SET available_at=0 WHERE kind='test' AND subscription_id IN
                           (SELECT id FROM guild_push_subscriptions WHERE endpoint=?)""", (expected,))
            quest = admin.post('/api/guild-hub/quests', json={
                'name': 'Push test', 'detail': 'Push test', 'mark': '视', 'coins': 1, 'capacity': 2,
            })
            self.assertEqual(quest.status_code, 200, quest.json)
            with app.app_context(), closing(manager_bridge.connect()) as db:
                with db:
                    web_push.enqueue(db, 'review', owner=user)
                rows = db.execute(
                    """SELECT endpoint,kind FROM guild_push_outbox q JOIN guild_push_subscriptions s
                       ON s.id=q.subscription_id WHERE vapid_key=?""", (public,),
                ).fetchall()
                self.assertCountEqual([(row['endpoint'], row['kind']) for row in rows], [
                    (expected, 'test'), (expected, 'quest'), (expected, 'review'), (expected + '-admin', 'quest'),
                ])
                with patch.object(web_push, '_send', return_value=410) as delivery:
                    self.assertTrue(web_push.deliver_one(db, config))
                    self.assertEqual(delivery.call_args.args[0]['endpoint'], expected)
            expired = device.get(url).json
            self.assertIsNone(expired['endpoint'])
            self.assertEqual(expired['test_delivery'], {'state': 'failed', 'code': 410})
            reply = admin.post('/association/api/logout', json={})
            self.assertEqual(reply.status_code, 200)
            with app.app_context(), closing(manager_bridge.connect()) as db:
                self.assertEqual(db.execute(
                    'SELECT COUNT(*) FROM guild_push_subscriptions WHERE vapid_key=?', (public,),
                ).fetchone()[0], 0)

    def test_native_local_ui_excludes_web_only_installer(self):
        from clients.build_frontend import adapt_template
        for name in ('_pwa_head.html', '_pwa_install.html'):
            self.assertEqual(adapt_template(name, (ROOT / 'templates' / name).read_text(encoding='utf-8')), '')
