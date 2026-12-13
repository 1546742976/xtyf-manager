"""Verify unified login, email auth, portal routing, dev bypass, mail inheritance, and guild hub controls."""
import base64
import hashlib
import io
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

from test_tasks import app_module, set_permissions
from common import DB_PATH


def _tiny_png_b64(color=(210, 170, 90)):
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), color).save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


class AssociationIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.name = 'guild_' + uuid4().hex[:12]
        self.email = f'{self.name}@example.invalid'
        self.local_password = 'local-test-password'
        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db, db:
            app_module.association.server.new_user(
                db, self.name, self.local_password, 'member', email=self.email, nickname='星火冒险家'
            )
            self.file = db.execute('SELECT id FROM guild_files WHERE username=?', (self.name,)).fetchone()[0]

    def _login_admin(self):
        admin = app_module.app.test_client()
        res = admin.post('/login', json=dict(username='admin', password='ci-test-password-only'))
        self.assertTrue(res.get_json()['ok'])
        return admin

    def _update_external(self, admin, username, action, **fields):
        users = admin.get('/api/guild-hub/overview').json['users']
        user = next(row for row in users if row['name'] == username)
        return admin.post(f"/api/guild-hub/users/{user['file_id']}/{action}",
                          json=dict(fields, revision=user['revision']))

    def _create_internal_member(self, admin, role='member', email=None):
        uname = 'mgr_' + uuid4().hex[:10]
        pwd = 'member-test-password'
        res = admin.post('/api/member', json=dict(name=uname, username=uname, password=pwd, role=role))
        self.assertTrue(res.get_json()['ok'])
        mid = res.get_json()['id']
        if email:
            with closing(sqlite3.connect(DB_PATH)) as db, db:
                db.execute(
                    'INSERT INTO member_email(member_id,address,verified,generation,requested_at) VALUES(?,?,1,?,0)',
                    (mid, email, uuid4().hex),
                )
        return uname, pwd, mid

    def test_announcement_management_and_tavern_visibility(self):
        admin = self._login_admin()
        edit_url = '/association/api/admin/announcements'
        read_url = '/association/api/announcements'
        self.assertIn('data-notice-admin', admin.get('/guild').text)
        self.assertEqual(admin.post(edit_url, json=dict(action='publish', title=self.name, content='First')).status_code, 200)
        notice = next(item for item in admin.get(read_url).json['items'] if item['title'] == self.name)
        self.client.post('/login', json=dict(username=self.name, password=self.local_password))
        self.assertIn(notice, self.client.get(read_url).json['items'])
        change = dict(action='edit', id=notice['id'], revision=0, title=self.name, content='Updated')
        self.assertEqual(self.client.post(edit_url, json=change).status_code, 403)
        internal, password, _ = self._create_internal_member(admin, role='manager')
        staff = app_module.app.test_client()
        staff.post('/login', json=dict(username=internal, password=password))
        self.assertEqual(staff.post(edit_url, json=change).status_code, 403)
        self.assertEqual(admin.post(edit_url, json=change).status_code, 200)
        self.assertIn(dict(notice, content='Updated'), self.client.get(read_url).json['items'])
        self.assertEqual(admin.post(edit_url, json=dict(action='withdraw', id=notice['id'], revision=1)).status_code, 200)
        self.assertNotIn(notice['id'], [item['id'] for item in self.client.get(read_url).json['items']])
        self.assertTrue(next(item for item in admin.get(edit_url).json['items'] if item['id'] == notice['id'])['withdrawn'])

        restore = dict(action='restore', id=notice['id'], revision=2)
        for client in (staff, self.client):
            self.assertEqual(client.post(edit_url, json=restore).status_code, 403)
        self.assertEqual(admin.post(edit_url, json=change).status_code, 409)
        self.assertEqual(admin.post(edit_url, json=restore).status_code, 200)
        self.assertIn(dict(notice, content='Updated'), self.client.get(read_url).json['items'])
        self.assertEqual(admin.post(edit_url, json=restore).status_code, 409)
        logs = [row for row in admin.get('/api/guild-hub/overview').json['logs']
                if row['category'] == 'announcements' and row['target'] == f"#{notice['id']}"]
        self.assertEqual([row['action'] for row in reversed(logs)], ['publish', 'edit', 'withdraw', 'restore'])
        with admin.session_transaction() as session:
            self.assertTrue(all(row['actor_id'] == session['uid'] for row in logs))
        self.assertTrue(logs[2]['details']['content_changed'])

    def test_two_admins_cannot_overwrite_roles_or_notices(self):
        admin = self._login_admin()
        name, password, _ = self._create_internal_member(admin, role='admin')
        other = app_module.app.test_client()
        self.assertTrue(other.post('/login', json=dict(username=name,password=password)).json['ok'])

        def race(first, second):
            barrier = Barrier(2)
            def submit(client, operation):
                barrier.wait(timeout=10)
                url, payload = operation
                return client.post(url, json=payload)
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(submit, client, op) for client, op in zip((admin, other), (first, second))]
                results = [f.result(timeout=25) for f in futures]
            self.assertEqual(sorted(r.status_code for r in results), [200,409])
            rejected = next(r for r in results if r.status_code == 409)
            self.assertIn('重新核对', rejected.json['error'])
            return results[0].status_code == 200

        _, _, mid = self._create_internal_member(admin)
        def member(client):
            return next(m for m in client.get('/api/members').json['members'] if m['id'] == mid)
        left, right = member(admin), member(other)
        role_url = f'/api/member/{mid}/role'
        first_won = race((role_url, dict(role='reserve', role_revision=left['role_revision'])),
                         (f'/api/member/{mid}/profile', dict(role='manager', name='编辑者修改姓名',
                                                            role_revision=right['role_revision'])))
        saved = member(admin)
        self.assertEqual((saved['role'], saved['role_revision'], saved['name']),
                         ('reserve' if first_won else 'manager', left['role_revision']+1,
                          left['name'] if first_won else '编辑者修改姓名'))
        self.assertEqual(other.post(role_url, json=dict(role='member')).status_code, 409)
        self.assertEqual(other.post(role_url, json=dict(role='member',role_revision=saved['role_revision'])).status_code, 200)
        self.assertEqual(admin.post(role_url, json=dict(role='admin',role_revision=left['role_revision'])).status_code, 409)

        url = '/association/api/admin/announcements'
        self.assertEqual(admin.post(url, json=dict(action='publish',title=self.name,content='初稿')).status_code, 200)
        def notice(client):
            return next(n for n in client.get(url).json['items'] if n['title'] == self.name)
        left, right = notice(admin), notice(other)
        def change(item, action, content='新稿'):
            return dict(id=item['id'], action=action, title=self.name, content=content, revision=item['revision'])
        first_won = race((url, change(left,'edit','甲稿')), (url, change(right,'edit','乙稿')))
        edited = notice(admin)
        self.assertEqual((edited['content'],edited['revision']), ('甲稿' if first_won else '乙稿',1))
        self.assertEqual(other.post(url,json=change(right,'withdraw')).status_code,409)
        race((url, change(edited,'withdraw')), (url, change(notice(other),'withdraw')))
        withdrawn = notice(admin)
        race((url, change(withdrawn,'restore')), (url, change(notice(other),'restore')))
        restored = notice(admin)
        self.assertEqual((restored['revision'], restored['withdrawn'], restored['content']), (3,0,edited['content']))
        self.assertEqual(other.post(url,json=change(edited,'withdraw')).status_code,409)
        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db:
            events = db.execute("SELECT action FROM guild_audit_logs WHERE category='announcements' AND target=? ORDER BY id",
                                (f"#{restored['id']}",)).fetchall()
            self.assertEqual(events, [('publish',),('edit',),('withdraw',),('restore',)])

    def test_permission_saves_check_the_row_seen_by_each_admin(self):
        admin = self._login_admin()
        username, password, _ = self._create_internal_member(admin, role='admin')
        other = app_module.app.test_client()
        self.assertTrue(other.post('/login', json=dict(username=username, password=password)).json['ok'])
        username, password, mid = self._create_internal_member(admin)
        staff = app_module.app.test_client()
        self.assertTrue(staff.post('/login', json=dict(username=username, password=password)).json['ok'])
        path = '/api/admin/permissions'

        def snapshot(client):
            return next(m for m in client.get(path).json['members'] if m['id'] == mid)

        def write(client, seen, values):
            return client.post(f'{path}/{mid}', json=dict(permissions=values, permission_revision=seen['permission_revision']))

        self.assertEqual(set_permissions(admin, mid, ['guild.manage']).status_code, 200)
        old = snapshot(admin)
        self.assertEqual(write(other, snapshot(other), []).status_code, 200)
        self.assertEqual(staff.get('/guild').status_code, 403)
        conflict = write(admin, old, ['guild.manage', 'assets.manage'])
        self.assertEqual(conflict.status_code, 409)
        self.assertIn('重新核对', conflict.json['error'])
        self.assertEqual(admin.post(f'{path}/{mid}', json={'permissions': ['guild.manage']}).status_code, 409)
        self.assertEqual(staff.get('/guild').status_code, 403)
        self.assertEqual(snapshot(admin)['explicit_permissions'], [])

        barrier = Barrier(2)
        def save(client, permission):
            seen = snapshot(client)
            barrier.wait(timeout=10)
            return permission, write(client, seen, [permission]).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(save, admin, 'guild.manage'), pool.submit(save, other, 'assets.manage')]
            results = [f.result(timeout=25) for f in futures]
        self.assertEqual(sorted(status for _, status in results), [200, 409])
        self.assertEqual(snapshot(admin)['explicit_permissions'], [p for p, status in results if status == 200])

    def test_suspended_grant_does_not_block_unrelated_saves_or_reappear_after_revocation(self):
        admin = self._login_admin()
        _, _, mid = self._create_internal_member(admin)
        self.assertEqual(set_permissions(admin, mid, ['guild.manage']).status_code, 200)
        path = '/api/admin/permissions'

        def snapshot():
            return next(m for m in admin.get(path).json['members'] if m['id'] == mid)

        old = snapshot()
        role = f'/api/member/{mid}/role'
        self.assertEqual(admin.post(role, json=dict(role='reserve', role_revision=old['role_revision'])).status_code, 200)
        self.assertEqual(admin.post(f'{path}/{mid}', json=dict(permissions=[],
                         permission_revision=old['permission_revision'])).status_code, 409)
        self.assertEqual(set_permissions(admin, mid, ['guild.manage', 'assets.manage']).status_code, 200)
        self.assertNotIn('guild.manage', snapshot()['permissions'])
        self.assertEqual(set_permissions(admin, mid, ['assets.manage']).status_code, 200)
        self.assertEqual(set_permissions(admin, mid, ['guild.manage', 'assets.manage']).status_code, 400)
        self.assertEqual(admin.post(role, json=dict(role='member', role_revision=snapshot()['role_revision'])).status_code, 200)
        self.assertEqual(snapshot()['explicit_permissions'], ['assets.manage'])

    def test_internal_role_switch_cannot_strand_tavern_claims(self):
        admin = self._login_admin()
        username, password, mid = self._create_internal_member(admin)
        member = app_module.app.test_client()
        credentials = dict(username=username, password=password)
        self.assertTrue(member.post('/login', json=credentials).json['ok'])
        hub = '/api/guild-hub'
        qid = admin.post(hub+'/quests', json=dict(name=self.name, detail='测试', mark='视', coins=20, capacity=1)).json['id']
        action = '/association/api/action'
        self.assertEqual(member.post(action, json=dict(id=qid, action='take')).status_code, 200)
        path = f'/api/member/{mid}'
        change = dict(role='reserve', role_revision=0)
        for endpoint in ('/role', '/profile'):
            payload = change if endpoint == '/role' else dict(change, name='不应保存的姓名')
            response = admin.post(path+endpoint, json=payload)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json['reason'], 'open_claims')
        self.assertEqual(member.get('/api/account/profile').json['profile']['name'], username)
        self.assertEqual(member.post(action, json=dict(id=qid, action='deliver', image=_tiny_png_b64(), note='交付')).status_code, 200)
        self.assertEqual(admin.post(path+'/role', json=change).status_code, 409)
        row = next(d for d in admin.get(hub+'/overview').json['deliveries'] if d['quest_id'] == qid)
        approve = f"{hub}/deliveries/{row['submission']}/approve"
        self.assertEqual(admin.post(approve, json=dict(revision=row['revision'])).status_code, 200)
        self.assertEqual(admin.post(path+'/profile', json=change).status_code, 200)
        self.assertEqual(member.get('/api/data').status_code, 401)
        self.assertEqual(admin.post(path+'/role', json=dict(role='member', role_revision=1)).status_code, 200)
        self.assertTrue(member.post('/login', json=credentials).json['ok'])
        self.assertEqual(member.get('/association/api/profile').json['balance'], 20)

    def test_server_filtered_audit_pages_preserve_visibility(self):
        admin = self._login_admin()
        username,password,mid = self._create_internal_member(admin)
        staff = app_module.app.test_client()
        staff.post('/login',json=dict(username=username,password=password))
        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db, db:
            expected = []
            for i in range(36):
                server = app_module.association.server
                server.record_audit(db, 'announcements','publish',self.name,None,'审核员',{'number':i})
                expected.append(db.execute('SELECT last_insert_rowid()').fetchone()[0])
            for i in range(125):
                server.record_audit(db, 'quests','edit',self.name,None,'审核员',{})
            for category,action in [('users','promote'),('deliveries','close'),('redemptions','edit')]:
                server.record_audit(db, category,action,self.name,None,'审核员',{})
        url = '/api/guild-hub/logs'
        self.assertEqual(staff.get(url).status_code, 403)
        self.assertEqual(set_permissions(admin, mid, ['guild.manage']).status_code, 200)
        filters = dict(category='announcements',q=self.name)
        first = staff.get(url,query_string=filters).json
        second = staff.get(url,query_string=dict(filters,before=first['next_before'])).json
        self.assertIsNone(second['next_before'])
        self.assertEqual([r['id'] for r in first['items']+second['items']], expected[::-1])
        for category in ('users','deliveries','redemptions'):
            params = dict(category=category,q=self.name)
            self.assertEqual(bool(staff.get(url,query_string=params).json['items']), category != 'users')
            self.assertTrue(admin.get(url,query_string=params).json['items'])

    def test_external_admin_role_retired(self):
        admin = self._login_admin()
        path = Path(app_module.app.config['ASSOCIATION_DB'])
        self.client.post('/login', json=dict(username=self.name, password=self.local_password, portal='association'))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE users SET role='admin' WHERE name=?", (self.name,))
        self.assertEqual(self.client.get('/association/api/admin').status_code, 403)
        self.assertEqual(self.client.get('/association/admin.html').status_code, 403)
        self.assertIsNone(self.client.get('/association/api/session-meta').json['hub_url'])
        app_module.association.server.initialize(path.parent)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT role FROM users WHERE name=?', (self.name,)).fetchone()[0], 'member')
        self.assertEqual(admin.post('/association/api/role', json=dict(name=self.name, role='admin')).status_code, 400)
        self.assertEqual(self._update_external(admin, self.name, 'role', role='admin').status_code, 400)
        self.assertEqual(admin.post('/api/guild-hub/users', json=dict(username='retired_role', role='admin')).status_code, 400)

    def test_local_member_uses_guild_only(self):
        credentials = dict(username=self.name, password=self.local_password)
        self.assertEqual(self.client.post('/api/client/login', json=credentials).status_code, 400)
        self.assertEqual(self.client.post('/login', json=credentials).json['redirect'], '/association/')
        self.assertEqual(self.client.get('/association/api/me').json, dict(name=self.name, role='member'))
        self.assertEqual(self.client.get('/association/api/admin').status_code, 403)
        self.assertEqual(self.client.get('/api/data').status_code, 401)

        root_redir = self.client.get('/')
        self.assertEqual(root_redir.status_code, 302)
        self.assertTrue(root_redir.headers['Location'].endswith('/association/'))
        login_redir = self.client.get('/login')
        self.assertEqual(login_redir.status_code, 302)
        self.assertTrue(login_redir.headers['Location'].endswith('/association/'))
        self.assertEqual(self.client.get('/login?portal=internal').status_code, 200)

        self.client.post('/logout')
        self.assertEqual(self.client.get('/association/api/me').status_code, 401)
        anon_root = self.client.get('/')
        self.assertEqual(anon_root.status_code, 302)
        self.assertIn('/login?next=/', anon_root.headers['Location'])

    def test_tavern_background_is_public_and_supports_revalidation(self):
        url = '/association/assets/bar-panorama.webp'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'image/webp')
        self.assertTrue(response.cache_control.public)
        self.assertTrue(response.cache_control.no_cache)
        self.assertNotIn('Set-Cookie', response.headers)
        self.assertNotIn('X-CSRF-Token', response.headers)
        cached = self.client.get(url, headers={'If-None-Match': response.headers['ETag']})
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.data, b'')
        self.assertTrue(cached.cache_control.public)
        version = hashlib.sha256(response.data).hexdigest()
        pinned = self.client.get(f'{url}?v={version}')
        self.assertEqual(pinned.data, response.data)
        self.assertTrue(pinned.cache_control.immutable)
        self.assertEqual(pinned.cache_control.max_age, 365 * 24 * 60 * 60)
        self.client.post('/login', json={'username': self.name, 'password': self.local_password})
        self.assertEqual(self.client.get('/association/').text.count(f'assets/bar-panorama.webp?v={version}'), 2)

    def test_tavern_asset_urls_only_change_for_modified_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assets = root / 'assets'
            assets.mkdir()
            background, frame = assets / 'background.webp', assets / 'frame.svg'
            background.write_bytes(b'old')
            frame.write_bytes(b'unchanged')
            (root / 'tavern.css').write_text(
                'a{background:url("assets/background.webp")} b{background:url("assets/frame.svg")}', encoding='utf-8',
            )
            with patch.object(app_module.association.server, 'ROOT', root):
                old = self.client.get('/association/tavern.css').text
                self.assertIn(f'background.webp?v={hashlib.sha256(b"old").hexdigest()}', old)
                unchanged = hashlib.sha256(frame.read_bytes()).hexdigest()
                self.assertIn(f'frame.svg?v={unchanged}', old)

                background.write_bytes(b'new artwork')
                updated = self.client.get('/association/tavern.css').text
                self.assertIn(f'background.webp?v={hashlib.sha256(b"new artwork").hexdigest()}', updated)
                self.assertIn(f'frame.svg?v={unchanged}', updated)
                self.assertNotIn(hashlib.sha256(b"old").hexdigest(), updated)

                old_url = '/association/assets/background.webp?v=' + hashlib.sha256(b'old').hexdigest()
                with self.client.get(old_url) as response:
                    self.assertEqual(response.data, b'new artwork')
                    self.assertTrue(response.cache_control.no_cache)
                    self.assertFalse(response.cache_control.immutable)

    def test_reward_photos_edits_and_listing_preserve_redemptions(self):
        admin = self._login_admin()
        hub = '/api/guild-hub/rewards'
        tavern = '/association/api/rewards'
        title = f'奖赏-{self.name}'
        image = _tiny_png_b64()
        self.assertEqual(admin.post(hub, json=dict(title=title, price=6, stock=3, image=image)).status_code, 200)

        def reward(named=title):
            items = admin.get('/api/guild-hub/overview').json['rewards']
            return next(item for item in items if item['title'] == named)

        rid = reward()['id']
        tavern_photo = f'{tavern}/photo/{rid}'
        hub_photo = f'{hub}/{rid}/photo'
        self.assertEqual(self.client.get(f'{tavern_photo}?raw=1').status_code, 401)
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=self.local_password)).status_code, 200)
        self.assertEqual(admin.get(f'{tavern_photo}?raw=1').data, base64.b64decode(image))
        response = self.client.get(f'{tavern_photo}?raw=1')
        self.assertEqual(response.mimetype, 'image/png')
        self.assertEqual(response.data, base64.b64decode(image))
        self.assertTrue(response.cache_control.private)
        self.assertTrue(response.cache_control.no_cache)
        self.assertFalse(response.cache_control.no_store)
        version = reward()['photo_revision']
        tag = response.headers['ETag']
        validators = {'If-None-Match': tag}
        for client, url in ((self.client, tavern_photo), (admin, hub_photo)):
            cached = client.get(f'{url}?raw=1', headers=validators)
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(cached.data, b'')
            self.assertTrue(cached.cache_control.private)
            self.assertTrue(cached.cache_control.no_cache)
        anonymous = app_module.app.test_client()
        denied = anonymous.get(f'{tavern_photo}?raw=1', headers=validators)
        self.assertEqual(denied.status_code, 401)
        self.assertTrue(denied.cache_control.no_store)
        legacy = self.client.get(tavern_photo)
        self.assertEqual(legacy.json['image'], f'data:image/png;base64,{image}')
        self.assertTrue(legacy.cache_control.no_store)

        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db, db:
            quest = db.execute("INSERT INTO quests(name,detail,mark,coins) VALUES('测试','测试','视',30)").lastrowid
            db.execute("INSERT INTO progress VALUES (?,?,'done',0,(SELECT coins FROM quests WHERE id=?))", (self.file, quest, quest))
        first = dict(id=rid, price=6, request=uuid4().hex)
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=first).status_code, 200)
        self.assertEqual(reward()['photo_revision'], version)
        self.assertEqual(self.client.get(f'{tavern_photo}?raw=1', headers=validators).status_code, 304)

        replacement = _tiny_png_b64((70, 80, 130))
        edit = dict(revision=reward()['revision'], price=8, stock=4, image=replacement)
        self.assertEqual(admin.post(f'{hub}/{rid}/edit', json=edit).status_code, 200)
        self.assertEqual(admin.post(f'{hub}/{rid}/edit', json=edit).status_code, 409)
        updated = self.client.get(f'{tavern_photo}?raw=1', headers=validators)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.data, base64.b64decode(replacement))
        self.assertNotEqual(updated.headers['ETag'], tag)
        self.assertEqual(reward()['photo_revision'], version + 1)
        self.assertEqual(admin.get(f'{hub_photo}?raw=1').data, base64.b64decode(replacement))
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=first).status_code, 200)
        second = dict(id=rid, price=6, request=uuid4().hex)
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=second).status_code, 409)
        self.assertEqual(reward()['stock'], 4)
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=dict(second, price=8)).status_code, 200)
        self.assertEqual(reward()['stock'], 3)

        self.assertEqual(admin.post(f'{hub}/{rid}/remove', json={}).status_code, 200)
        self.assertFalse(reward()['active'])
        self.assertTrue(reward()['has_redemptions'])
        old_image = {'If-None-Match': updated.headers['ETag']}
        self.assertEqual(self.client.get(f'{tavern_photo}?raw=1', headers=old_image).status_code, 404)
        self.assertEqual(admin.get(f'{hub_photo}?raw=1', headers=old_image).status_code, 304)
        self.assertEqual(admin.post(f'{hub}/{rid}/delete', json={}).status_code, 409)
        orders = self.client.get(tavern).json['history']
        self.assertEqual([order['cost'] for order in orders], [8, 6])

        relist_path = f'{hub}/{rid}/relist'
        self.assertEqual(self.client.post(relist_path, json={}).status_code, 401)
        username, password, _ = self._create_internal_member(admin)
        member = app_module.app.test_client()
        self.assertTrue(member.post('/login', json=dict(username=username, password=password)).json['ok'])
        self.assertEqual(member.post(relist_path, json={}).status_code, 403)
        self.assertEqual(admin.post(relist_path, json={}).status_code, 200)
        relisted = reward()
        self.assertTrue(relisted['active'])
        self.assertTrue(relisted['has_redemptions'])
        catalogue = self.client.get(tavern).json
        item = next(item for item in catalogue['items'] if item['id'] == rid)
        self.assertEqual((item['price'], item['stock']), (8, 3))
        self.assertEqual([(order['id'], order['cost']) for order in catalogue['history']],
                         [(order['id'], order['cost']) for order in orders])
        self.assertEqual(self.client.get(f'{tavern_photo}?raw=1').data, base64.b64decode(replacement))
        self.assertEqual(admin.post(relist_path, json={}).status_code, 200)
        self.assertEqual(reward()['revision'], relisted['revision'])
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=dict(id=rid, price=8, request=uuid4().hex)).status_code, 200)

        mistake = f'{title}-误建'
        self.assertEqual(admin.post(hub, json=dict(title=mistake, price=2, stock=1, image=image)).status_code, 200)
        mistaken_id = reward(mistake)['id']
        self.assertEqual(admin.post(f'{hub}/{mistaken_id}/remove', json={}).status_code, 200)
        self.assertEqual(admin.post(f'{hub}/{mistaken_id}/delete', json={}).status_code, 200)
        self.assertEqual(admin.get(f'{hub}/{mistaken_id}/photo?raw=1').status_code, 404)
        self.assertEqual(admin.post(f'{hub}/{mistaken_id}/relist', json={}).status_code, 404)

    def test_redemption_review_correction_and_cancel_mail(self):
        # notify_next consumes the oldest eligible order. Keep this case's
        # outbox independent of any orders left by other integration tests.
        base = app_module.app.config['ASSOCIATION_DB']
        db_path = str(Path(self.enterContext(tempfile.TemporaryDirectory())) / 'guild.sqlite3')
        with closing(sqlite3.connect(base)) as source, closing(sqlite3.connect(db_path)) as isolated, isolated:
            source.backup(isolated)
            isolated.execute('DELETE FROM redemptions')
        self.enterContext(patch.dict(app_module.app.config, ASSOCIATION_DB=db_path))
        admin = self._login_admin()
        hub = '/api/guild-hub'
        tavern = '/association/api/rewards'
        self.assertTrue(self.client.post('/login', json={'username': self.name, 'password': self.local_password}).json['ok'])
        with closing(sqlite3.connect(db_path)) as db, db:
            quest = db.execute("INSERT INTO quests(name,detail,mark,coins) VALUES('测试','测试','视',20)").lastrowid
            db.execute("INSERT INTO progress VALUES (?,?,'done',0,(SELECT coins FROM quests WHERE id=?))", (self.file, quest, quest))
        image = _tiny_png_b64()
        for title, price in [('徽章', 6), ('贴纸', 9)]:
            self.assertEqual(admin.post(f'{hub}/rewards', json=dict(title=title+self.name, price=price, stock=1, image=image)).status_code, 200)
        items = {item['title']: item['id'] for item in self.client.get(tavern).json['items']}
        badge, sticker = items['徽章'+self.name], items['贴纸'+self.name]
        request = dict(id=badge, price=6, request=uuid4().hex)
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=request).json['status'], 'pending')
        self.assertEqual(self.client.get(tavern).json['balance'], 14)

        with tempfile.TemporaryDirectory() as outbox, closing(sqlite3.connect(db_path)) as db:
            db.row_factory = sqlite3.Row
            config = dict(mode='preview', sender='guild@example.invalid', preview_dir=outbox)
            self.assertTrue(app_module.association.rewards.notify_next(db, config))
            mail, = Path(outbox).glob('*.eml')
            pending_message = BytesParser(policy=policy.default).parsebytes(mail.read_bytes())
            self.assertIn('待审核', pending_message['Subject'])

        def listing(status):
            return admin.get(f'{hub}/redemptions', query_string={'status': status, 'q': self.name}).json['items']

        order, = listing('pending')
        path = f'{hub}/redemptions/{order["id"]}'
        self.assertEqual(self.client.get(f'{hub}/redemptions').status_code, 401)
        self.assertEqual(self.client.post(f'{path}/approve', json={'revision': 0}).status_code, 401)
        name, password, _ = self._create_internal_member(admin)
        other = app_module.app.test_client()
        self.assertTrue(other.post('/login', json={'username': name, 'password': password}).json['ok'])
        self.assertEqual(other.get(f'{hub}/redemptions').status_code, 403)
        self.assertEqual(other.post(f'{path}/approve', json={'revision': 0}).status_code, 403)

        price_payload = dict(revision=order['revision'], reward=sticker, cost=21, reason='更换奖赏')
        self.assertEqual(admin.post(f'{path}/edit', json=price_payload).status_code, 409)
        self.assertEqual(listing('pending')[0]['reward'], badge)
        self.assertTrue(admin.post(f'{path}/edit', json=dict(price_payload, cost=9)).json['ok'])
        self.assertEqual(self.client.post(f'{tavern}/redeem', json=request).json['status'], 'pending')
        state = self.client.get(tavern).json
        self.assertEqual(state['balance'], 11)
        stocks = {item['id']: item['stock'] for item in state['items']}
        self.assertEqual((stocks[badge], stocks[sticker]), (1, 0))
        self.assertEqual(admin.post(f'{path}/approve', json={'revision': order['revision']}).status_code, 409)
        self.assertTrue(admin.post(f'{path}/approve', json={'revision': listing('pending')[0]['revision']}).json['ok'])
        self.assertEqual(self.client.get(tavern).json['balance'], 11)

        with tempfile.TemporaryDirectory() as outbox:
            config = dict(mode='preview', sender='guild@example.invalid', preview_dir=outbox)
            with patch.dict(app_module.app.config, MAIL_SETTINGS=config):
                order, = listing('approved')
                self.assertTrue(order['can_notify'])
                cancel = dict(revision=order['revision'], reason='奖赏信息登记有误', notify=True)
                self.assertTrue(admin.post(f'{path}/cancel', json=cancel).json['mail_queued'])
                self.assertEqual(admin.post(f'{path}/cancel', json=cancel).status_code, 409)
                with closing(sqlite3.connect(db_path)) as db:
                    db.row_factory = sqlite3.Row
                    self.assertTrue(app_module.association.rewards.notify_next(db, config))
                mail, = Path(outbox).glob('*.eml')
                message = BytesParser(policy=policy.default).parsebytes(mail.read_bytes())
                self.assertEqual(str(message['To']), self.email)
                self.assertIn('9 铜币已退回余额', message.get_content())
                self.assertIn(cancel['reason'], message.get_content())

        state = self.client.get(tavern).json
        self.assertEqual(state['balance'], 20)
        self.assertEqual(next(item['stock'] for item in state['items'] if item['id'] == sticker), 1)
        self.assertEqual(state['history'][0]['status'], 'cancelled')
        self.assertEqual(state['history'][0]['cancel_reason'], cancel['reason'])
        self.assertEqual(self.client.get('/association/api/profile').json['orders'][0]['status'], 'cancelled')
        history = admin.get(f'{path}/history').json['history']
        self.assertEqual([entry['action'] for entry in history], ['cancel', 'approve', 'edit'])
        self.assertEqual((history[2]['details']['before']['cost'], history[2]['details']['after']['cost']), (6, 9))
        self.assertEqual(listing('cancelled')[0]['mail'], 'sent')
        restricted = other.get(f'{hub}/overview')
        self.assertEqual(restricted.status_code, 403)
        self.assertNotIn('logs', restricted.json)

    def test_legacy_payout_migration_prefers_approval_and_preserves_legacy_fallback(self):
        from modules.association import server
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'guild.sqlite3'
            with closing(sqlite3.connect(path)) as db, db:
                server._create_schema(db)
                quest = db.execute("INSERT INTO quests(name,detail,mark,coins) VALUES('历史','验收','控',15)").lastrowid
                db.executemany("INSERT INTO users(name,salt,hash) VALUES(?,'','')",
                               [(name,) for name in ('zero', 'earned', 'legacy', 'open')])
                for name in ('zero', 'earned', 'legacy'):
                    db.execute("INSERT INTO progress VALUES(?,?,'done',1)", (name, quest))
                db.execute("INSERT INTO progress VALUES('open',?,'submitted',1)", (quest,))
                for name, coins in [('zero', 0), ('earned', 80)]:
                    server.record_quest_history(db, quest, 'approve', None, '审核', '',
                                                {'submitter':name}, {'coins':coins})
            server.initialize(Path(directory))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('UPDATE quests SET coins=2')
            server.initialize(Path(directory))
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(dict(db.execute('''SELECT f.username,p.awarded_coins FROM progress p
                                                   JOIN guild_files f ON f.id=p.file_id''')),
                                 {'zero':0, 'earned':80, 'legacy':15, 'open':None})

    def test_existing_redemptions_migrate_as_approved(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""CREATE TABLE redemptions(id INTEGER PRIMARY KEY, member TEXT, reward INTEGER,
                                 cost INTEGER, created INTEGER, request TEXT, mail TEXT, retry INTEGER);
                                INSERT INTO redemptions VALUES (1,'member',2,8,10,'request','sent',0);""")
            app_module.association.rewards.initialize(db)
            app_module.association.rewards.initialize(db)
            self.assertEqual(db.execute('SELECT status, cost, mail FROM redemptions WHERE id=1').fetchone(), ('approved', 8, 'sent'))

    def test_internal_creation_preserves_external_login_and_history(self):
        admin = self._login_admin()
        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db, db:
            quest = db.execute("INSERT INTO quests(name,detail,mark,coins) VALUES('旧委托','测试','视',20)").lastrowid
            db.execute("INSERT INTO progress VALUES (?,?,'done',0,(SELECT coins FROM quests WHERE id=?))", (self.file, quest, quest))
            reward = db.execute("INSERT INTO rewards(title,price,mime,photo) VALUES('徽章',6,'image/png',X'00')").lastrowid
            db.execute("INSERT INTO redemptions(file_id,reward,cost,created,request,mail) VALUES(?,?,6,0,'test','sent')",
                       (self.file, reward))
        for identifier in (self.name, self.email.upper()):
            response = admin.post('/api/member', json=dict(name=identifier, role='reserve'))
            self.assertEqual(response.status_code, 409)
            self.assertIn('酒馆账号', response.json['error'])
        fresh = self.name + '_new'
        batch = admin.post('/api/members/import', json={'text': f'{fresh}\n{self.name}\n{self.email}'})
        self.assertEqual(batch.status_code, 400)
        self.assertEqual([e['line'] for e in batch.json['failures']], [2, 3])
        self.assertEqual(batch.json['created'], [])
        self.assertTrue(admin.post('/api/member', json=dict(name='星火冒险家', username=fresh)).json['ok'])
        member, password, mid = self._create_internal_member(admin)
        staff = app_module.app.test_client()
        staff.post('/login', json=dict(username=member, password=password))
        self.assertEqual(staff.post('/api/account/profile', json=dict(username=self.name)).status_code, 409)
        self.assertEqual(admin.post(f'/api/member/{mid}/profile', json=dict(username=self.email)).status_code, 409)
        for identifier in (self.email, self.name):
            self.assertEqual(self.client.post('/login', json=dict(username=identifier, password=self.local_password)).status_code, 200)
            profile = self.client.get('/association/api/profile').json
            self.assertEqual((profile['nickname'], profile['balance']), ('星火冒险家', 14))
            self.assertEqual(profile['tasks'][0]['status'], 'done')
            self.assertEqual(profile['orders'][0]['title'], '徽章')
            self.client.post('/logout')

    def test_external_registration_creation_and_rename_respect_internal_name(self):
        admin = self._login_admin()
        internal, _, _ = self._create_internal_member(admin)
        payload = dict(username=internal, password=self.local_password, email=internal+'@example.invalid',
                       real_name='测试', student_id='202600001')
        with patch.dict(app_module.app.config, DEV_AUTH_BYPASS=True):
            self.assertEqual(self.client.post('/association/api/register', json=payload).status_code, 409)
        self.assertEqual(admin.post('/api/guild-hub/users', json=payload).status_code, 409)
        self.assertEqual(self._update_external(admin, self.name, 'rename', new_name=internal).status_code, 409)

    def test_concurrent_internal_and_external_creation_has_one_owner(self):
        admin = self._login_admin()
        other_admin = self._login_admin()
        name = self.name + '_race'
        start = Barrier(2)
        def create(client, url):
            start.wait(timeout=10)
            return client.post(url, json=dict(name=name, username=name)).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            internal = pool.submit(create, admin, '/api/member')
            external = pool.submit(create, other_admin, '/api/guild-hub/users')
            self.assertEqual(sorted((internal.result(), external.result())), [200, 409])
        with closing(sqlite3.connect(DB_PATH)) as members, closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as guild:
            self.assertEqual(members.execute('SELECT count(*) FROM members WHERE username=?', (name,)).fetchone()[0]
                             + guild.execute('SELECT count(*) FROM users WHERE name=?', (name,)).fetchone()[0], 1)

    def test_manager_wins_collision_and_disable_revokes_access(self):
        admin = self._login_admin()
        # Simulate a pre-existing collision from before cross-store validation.
        _, password, mid = self._create_internal_member(admin)
        with closing(sqlite3.connect(DB_PATH)) as db, db:
            db.execute('UPDATE members SET username=? WHERE id=?', (self.name, mid))
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=self.local_password)).status_code, 400)
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=password)).status_code, 200)
        who = self.client.get('/association/api/me').json
        self.assertNotEqual(who['name'], self.name)
        self.assertEqual(who['role'], 'member')
        self.assertEqual(self.client.get('/association/api/admin').status_code, 403)
        self.assertTrue(admin.post(f'/api/member/{mid}/toggle', json={}).json['ok'])
        self.assertEqual(self.client.get('/association/api/me').status_code, 401)
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=self.local_password)).status_code, 400)

    def test_portal_separation_email_login_and_page_redirects(self):
        unauth = self.client.get('/association/')
        self.assertEqual(unauth.status_code, 302)
        self.assertIn('/login?portal=association', unauth.headers['Location'])

        # Internal portal rejects external account with 403 portal_mismatch
        mismatch = self.client.post('/login', json=dict(
            username=self.email, password=self.local_password, portal='internal'
        ))
        self.assertEqual(mismatch.status_code, 403)
        self.assertEqual(mismatch.get_json()['portal_mismatch'], 'association')

        # External portal accepts external account via verified email
        ext_ok = self.client.post('/login', json=dict(
            username=self.email, password=self.local_password, portal='association'
        ))
        self.assertEqual(ext_ok.status_code, 200)
        self.assertEqual(ext_ok.get_json()['redirect'], '/association/')
        self.assertEqual(self.client.get('/association/api/me').json, dict(name=self.name, role='member'))
        self.client.post('/logout')

        # Internal member can log in via verified email on web and native client, but only authorized staff can open /guild
        admin = self._login_admin()
        internal_email = f'int_{uuid4().hex[:8]}@example.invalid'
        uname, pwd, _ = self._create_internal_member(admin, role='member', email=internal_email)
        web_client = app_module.app.test_client()
        web_ok = web_client.post('/login', json=dict(username=internal_email, password=pwd, portal='internal'))
        self.assertEqual(web_ok.status_code, 200)
        self.assertTrue(web_ok.get_json()['ok'])
        self.assertEqual(web_client.get('/association/admin.html').status_code, 403)
        admin_redirect = admin.get('/association/admin.html')
        self.assertEqual(admin_redirect.status_code, 302)
        self.assertTrue(admin_redirect.headers['Location'].endswith('/guild'))
        relogin = app_module.app.test_client().post('/login', json=dict(
            username=internal_email, password=pwd, portal='internal'
        ))
        self.assertEqual(relogin.status_code, 200)
        self.assertEqual(relogin.get_json()['redirect'], '/')
        native_client = app_module.app.test_client()
        native_ok = native_client.post('/api/client/login', json=dict(username=internal_email, password=pwd))
        self.assertEqual(native_ok.status_code, 200)

    def test_mail_inheritance_preview_and_dev_bypass(self):
        old_mail = app_module.app.config['MAIL_SETTINGS'].copy()
        old_bypass = app_module.app.config.get('DEV_AUTH_BYPASS', False)
        admin = self._login_admin()
        try:
            with tempfile.TemporaryDirectory() as preview_dir:
                app_module.app.config['MAIL_SETTINGS'].update(
                    mode='preview',
                    base_url='http://127.0.0.1:8520',
                    sender='team@example.invalid',
                    preview_dir=preview_dir,
                )
                app_module.app.config['DEV_AUTH_BYPASS'] = True

                # Ensure mail_config is cleared (pure inheritance)
                self.assertEqual(admin.post('/api/guild-hub/mail', json={'use_override': False}).status_code, 200)
                overview = admin.get('/api/guild-hub/overview').get_json()
                self.assertEqual(overview['mail']['effective_source'], 'preview')

                # Register custom username (Chinese + non-pinyin nickname) using code echoed in dev_bypass mode
                reg_user = f'旅人_{uuid4().hex[:6]}'
                reg_email = f'traveler_{uuid4().hex[:6]}@example.invalid'
                code_res = self.client.post('/association/api/register/code', json={
                    'username': reg_user, 'email': reg_email
                })
                self.assertEqual(code_res.status_code, 200)
                dev_code = code_res.get_json().get('dev_code')
                self.assertRegex(dev_code, r'^[0-9]{6}$')
                self.assertTrue(any(Path(preview_dir).glob('guild-*.eml')))

                # Missing real_name or student_id must be rejected
                direct_user = f'星火_{uuid4().hex[:6]}'
                direct_email = f'spark_{uuid4().hex[:6]}@example.invalid'
                self.assertEqual(self.client.post('/association/api/register', json={
                    'username': direct_user,
                    'student_id': '162310401',
                    'email': direct_email,
                    'password': 'custom!password#2026',
                    'code': '',
                }).status_code, 400)
                self.assertEqual(self.client.post('/association/api/register', json={
                    'username': direct_user,
                    'real_name': '王星火',
                    'email': direct_email,
                    'password': 'custom!password#2026',
                    'code': '',
                }).status_code, 400)

                # Also test code-less direct registration under DEV_AUTH_BYPASS=1
                reg_res = self.client.post('/association/api/register', json={
                    'username': direct_user,
                    'nickname': '自定义冒险昵称',
                    'real_name': '王星火',
                    'student_id': '162310401',
                    'email': direct_email,
                    'password': 'custom!password#2026',
                    'code': '',
                })
                self.assertEqual(reg_res.status_code, 200)
                self.assertEqual(reg_res.get_json()['name'], direct_user)

                # Save optional override, then revert back to inheriting Manager mail
                save_override = admin.post('/api/guild-hub/mail', json={
                    'use_override': True,
                    'host': 'smtp.example.invalid',
                    'port': 465,
                    'mode': 'ssl',
                    'sender': 'guild@example.invalid',
                    'recipient': 'notify@example.invalid',
                    'username': 'guild@example.invalid',
                    'password': 'secret-smtp-password',
                })
                self.assertEqual(save_override.status_code, 200)
                self.assertTrue(admin.get('/api/guild-hub/overview').get_json()['mail']['use_override'])
                self.assertEqual(admin.post('/api/guild-hub/mail', json={'use_override': False}).status_code, 200)
                self.assertFalse(admin.get('/api/guild-hub/overview').get_json()['mail']['use_override'])
        finally:
            app_module.app.config['MAIL_SETTINGS'] = old_mail
            app_module.app.config['DEV_AUTH_BYPASS'] = old_bypass

    def test_internal_member_quest_lifecycle_and_permissions(self):
        old_mail = app_module.app.config['MAIL_SETTINGS'].copy()
        admin = self._login_admin()
        uname, pwd, mid = self._create_internal_member(admin, role='member')
        member_client = app_module.app.test_client()
        self.assertTrue(member_client.post('/login', json=dict(username=uname, password=pwd)).get_json()['ok'])

        with tempfile.TemporaryDirectory() as preview_dir:
            try:
                app_module.app.config['MAIL_SETTINGS'].update(
                    mode='preview',
                    base_url='http://127.0.0.1:8520',
                    sender='team@example.invalid',
                    preview_dir=preview_dir,
                )
                self.assertEqual(member_client.get('/guild').status_code, 403)
                self.assertEqual(member_client.post('/api/guild-hub/quests', json={}).status_code, 403)
                self.assertEqual(set_permissions(admin, mid, ['guild.manage']).status_code, 200)
                self.assertEqual(member_client.get('/association/api/session-meta').json['hub_url'], '/guild')
                self.assertEqual(member_client.get('/association/api/admin/announcements').status_code, 200)
                self.assertEqual(member_client.get('/guild').status_code, 200)
                pub = member_client.post('/api/guild-hub/quests', json=dict(
                    name='视觉标定任务', detail='标定步兵云台相机', mark='视', coins=15, capacity=2
                ))
                self.assertEqual(pub.status_code, 200)
                qid = pub.get_json()['id']

                def quest_revision():
                    quests = member_client.get('/api/guild-hub/overview').json['quests']
                    return next(q['revision'] for q in quests if q['id'] == qid)

                edit = member_client.post(f'/api/guild-hub/quests/{qid}/edit', json=dict(
                    name='视觉标定任务V2', detail='含双目标定', mark='视', coins=20, capacity=3, revision=quest_revision()
                ))
                self.assertEqual(edit.status_code, 200)

                # External user verifies status: None -> 'taken' -> 'submitted' (coins still 0!)
                self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=self.local_password)).status_code, 200)
                before_q = next(q for q in self.client.get('/association/api/quests').get_json()['quests'] if q['id'] == qid)
                self.assertIsNone(before_q['status'])
                self.assertEqual(self.client.post('/association/api/action', json=dict(id=qid, action='take')).status_code, 200)
                taken_q = next(q for q in self.client.get('/association/api/quests').get_json()['quests'] if q['id'] == qid)
                self.assertEqual(taken_q['status'], 'taken')
                deliver1 = self.client.post('/association/api/action', json=dict(
                    id=qid, action='deliver', note='初次提交标定', image=_tiny_png_b64()
                ))
                self.assertEqual(deliver1.status_code, 200)
                self.assertEqual(deliver1.get_json()['status'], 'submitted')
                submitted_q = next(q for q in self.client.get('/association/api/quests').get_json()['quests'] if q['id'] == qid)
                self.assertEqual(submitted_q['status'], 'submitted')
                self.assertEqual(self.client.get('/association/api/profile').get_json()['balance'], 0)

                # Locate submission ID in /api/guild-hub/overview and reject with email notification
                ov1 = member_client.get('/api/guild-hub/overview').get_json()
                sub_entry = next(d for d in ov1['deliveries'] if d['quest_id'] == qid and d['user_name'] == self.name)
                sid = sub_entry['submission']
                reject_url = f'/api/guild-hub/deliveries/{sid}/reject'
                review = dict(reason='标定棋盘格角点不够清晰', revision=sub_entry['revision'])
                self.assertEqual(member_client.post(reject_url, json=dict(review, reason='')).status_code, 400)
                rej = member_client.post(reject_url, json=review)
                self.assertEqual(rej.status_code, 200)
                rej_data = rej.get_json()
                self.assertEqual(rej_data['status'], 'taken')
                self.assertTrue(rej_data['mail_sent'])
                self.assertEqual(rej_data['mail_to'], self.email)
                # Duplicate reject is rejected (409), quest returned to taken, balance still 0
                self.assertEqual(member_client.post(reject_url, json=review).status_code, 409)
                rejected_q = next(q for q in self.client.get('/association/api/quests').get_json()['quests'] if q['id'] == qid)
                self.assertEqual(rejected_q['status'], 'taken')
                self.assertEqual(rejected_q['review_status'], 'rejected')
                self.assertEqual(rejected_q['review_note'], '标定棋盘格角点不够清晰')
                self.assertEqual(self.client.get('/association/api/profile').get_json()['balance'], 0)

                import email, email.policy
                eml_files = sorted(Path(preview_dir).glob('guild-*.eml'), key=lambda p: p.stat().st_mtime)
                self.assertTrue(eml_files)
                parsed_mail = email.message_from_bytes(eml_files[-1].read_bytes(), policy=email.policy.default)
                self.assertEqual(parsed_mail['To'], self.email)
                self.assertIn('视觉标定任务V2', parsed_mail['Subject'])
                self.assertIn('标定棋盘格角点不够清晰', parsed_mail.get_content())

                # User re-submits delivery -> pending review again -> internal member approves -> coins awarded
                self.assertEqual(self.client.post('/association/api/action', json=dict(
                    id=qid, action='deliver', note='已重拍高清棋盘格截图', image=_tiny_png_b64()
                )).status_code, 200)
                delivery = member_client.get(f'/api/guild-hub/submissions/{sid}').json['delivery']
                approval = dict(note='符合验收标准', revision=delivery['revision'])
                app_res = member_client.post(f'/api/guild-hub/deliveries/{sid}/approve', json=approval)
                self.assertEqual(app_res.status_code, 200)
                self.assertEqual(app_res.get_json()['coins'], 20)
                self.assertEqual(member_client.post(f'/api/guild-hub/deliveries/{sid}/approve', json=approval).status_code, 409)
                done_q = next(q for q in self.client.get('/association/api/quests').get_json()['quests'] if q['id'] == qid)
                self.assertEqual(done_q['status'], 'done')
                self.assertEqual(self.client.get('/association/api/profile').get_json()['balance'], 20)

                # Internal member withdraws the quest -> hidden on tavern board, action rejected, coins preserved
                self.assertEqual(member_client.post(f'/api/guild-hub/quests/{qid}/withdraw',
                                                   json=dict(reason='任务已关闭', revision=quest_revision())).status_code, 200)
                board_ids = [q['id'] for q in self.client.get('/association/api/quests').get_json()['quests']]
                self.assertNotIn(qid, board_ids)
                self.assertEqual(self.client.post('/association/api/action', json=dict(id=qid, action='take')).status_code, 409)
                self.assertEqual(self.client.get('/association/api/profile').get_json()['balance'], 20)

                # Restore quest & verify full history + audit logs
                self.assertEqual(member_client.post(f'/api/guild-hub/quests/{qid}/restore',
                                                   json=dict(revision=quest_revision())).status_code, 200)
                hist = member_client.get(f'/api/guild-hub/quests/{qid}/history').get_json()['history']
                self.assertEqual([h['action'] for h in hist], ['restore', 'withdraw', 'approve', 'reject', 'edit', 'publish'])
                self.assertEqual(hist[4]['before']['coins'], 15)
                self.assertEqual(hist[4]['after']['coins'], 20)

                self.assertTrue(ov1['permissions']['manage_users'])
                self.assertFalse(ov1['permissions']['promote'])
                self.assertEqual(set_permissions(admin, mid, []).status_code, 200)
                self.assertEqual(member_client.get('/association/api/admin/announcements').status_code, 403)
                self.assertIsNone(member_client.get('/association/api/session-meta').json['hub_url'])
                self.assertEqual(member_client.post('/api/guild-hub/users', json=dict(username='nope_user')).status_code, 403)
                target = next(u for u in ov1['users'] if u['name'] == self.name)
                self.assertEqual(member_client.post(f"/api/guild-hub/users/{target['file_id']}/ban",
                                                   json=dict(banned=True, revision=target['revision'])).status_code, 403)
                self.assertEqual(member_client.post('/api/guild-hub/mail', json=dict(use_override=False)).status_code, 403)
            finally:
                app_module.app.config['MAIL_SETTINGS'] = old_mail

    def test_internal_admin_external_user_lifecycle(self):
        admin = self._login_admin()
        ext_name = 'ext_' + uuid4().hex[:10]
        ext_email = f'{ext_name}@example.invalid'
        created = admin.post('/api/guild-hub/users', json=dict(
            username=ext_name, email=ext_email, nickname='旧昵称', real_name='测试员', role='member'
        ))
        self.assertEqual(created.status_code, 200)
        gen_pwd = created.get_json()['generated_password']
        file_id = next(row['file_id'] for row in admin.get('/api/guild-hub/overview').json['users']
                       if row['name'] == ext_name)

        # Publish quest & take it as external user so we verify cascade rename & hard delete
        qid = admin.post('/api/guild-hub/quests', json=dict(
            name='外协测试任务', detail='检查级联重命名与删除', mark='控', coins=12, capacity=2
        )).get_json()['id']
        ext = app_module.app.test_client()
        self.assertEqual(ext.post('/login', json=dict(username=ext_name, password=gen_pwd, portal='association')).status_code, 200)
        self.assertEqual(ext.post('/association/api/action', json=dict(id=qid, action='take')).status_code, 200)

        # Ban immediately revokes session and blocks login
        self.assertEqual(self._update_external(admin, ext_name, 'ban', banned=True, reason='违规').status_code, 200)
        self.assertEqual(ext.get('/association/api/me').status_code, 401)
        banned_login = ext.post('/login', json=dict(username=ext_name, password=gen_pwd, portal='association'))
        self.assertEqual(banned_login.status_code, 403)
        self.assertTrue(banned_login.get_json()['banned'])

        # Unban + reset password + update email + role change
        self.assertEqual(self._update_external(admin, ext_name, 'ban', banned=False).status_code, 200)
        new_pwd = 'admin-reset-pass-99'
        self.assertEqual(self._update_external(admin, ext_name, 'reset-password', password=new_pwd).status_code, 200)
        new_email = f'updated_{uuid4().hex[:8]}@example.invalid'
        self.assertEqual(self._update_external(admin, ext_name, 'email', email=new_email).status_code, 200)
        self.assertEqual(self._update_external(admin, ext_name, 'role', role='reader').status_code, 200)

        # Renaming does not move the claim to the next holder of the login.
        renamed = 'renamed_' + uuid4().hex[:8]
        self.assertEqual(self._update_external(admin, ext_name, 'rename', new_name=renamed).status_code, 200)
        self.assertEqual(ext.post('/login', json=dict(username=renamed, password=new_pwd, portal='association')).status_code, 200)
        profile = ext.get('/association/api/profile').get_json()
        self.assertEqual(profile['name'], renamed)
        self.assertEqual(profile['role'], 'reader')
        self.assertEqual(len(profile['tasks']), 1)
        self.assertEqual(admin.post('/api/guild-hub/users', json=dict(
            username=ext_name, password='new-holder-password', role='member'
        )).status_code, 200)
        reused = app_module.app.test_client()
        self.assertEqual(reused.post('/login', json=dict(username=ext_name, password='new-holder-password')).status_code, 200)
        self.assertEqual(reused.get('/association/api/profile').json['tasks'], [])

        # Hard delete requires exact confirm_name and removes all rows
        self.assertEqual(self._update_external(admin, renamed, 'delete', confirm_name='wrong').status_code, 400)
        self.assertEqual(self._update_external(admin, renamed, 'delete', confirm_name=renamed).status_code, 200)
        self.assertEqual(ext.get('/association/api/me').status_code, 401)
        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM users WHERE name=?', (renamed,)).fetchone())
            self.assertIsNone(db.execute('SELECT 1 FROM progress WHERE file_id=?', (file_id,)).fetchone())
            self.assertIsNone(db.execute('SELECT 1 FROM profiles WHERE name=?', (renamed,)).fetchone())

    def test_login_portal_exclusivity_and_unified_tavern_ui(self):
        internal_login = self.client.get('/login').get_data(as_text=True)
        self.assertIn('id="open-recovery" type="button">', internal_login)
        self.assertIn('id="guild-auth-actions" hidden', internal_login)

        guild_login = self.client.get('/login?portal=association').get_data(as_text=True)
        self.assertIn('id="open-recovery" type="button" hidden', guild_login)
        self.assertIn('id="guild-auth-actions">', guild_login)
        self.assertIn('name="reg_real_name" maxlength="48" autocomplete="name" required', guild_login)
        self.assertIn('name="reg_student_id" maxlength="32" required', guild_login)
        self.assertNotIn('验证码（', guild_login)

        # Log in as external member and verify diegetic in-scene hotspots + pure exchange rewards page
        self.assertEqual(self.client.post('/login', json=dict(
            username=self.name, password=self.local_password, portal='association'
        )).status_code, 200)
        with self.client.get('/association/') as resp:
            hall_html = resp.get_data(as_text=True)
        self.assertNotIn('class="tavern-header"', hall_html)
        for marker in (
            'data-scene-spot="profile"',
            'data-scene-spot="rewards"',
            'data-scene-spot="staff"',
            'href="/guild"',
            'data-scene-spot="logout"',
            'id="contract-close"',
            '签字领取委托',
            '落款提交交付',
        ):
            self.assertIn(marker, hall_html)
        with self.client.get('/association/profile.html') as resp:
            profile_html = resp.get_data(as_text=True)
        self.assertNotIn('class="tavern-header"', profile_html)
        self.assertIn('class="wood-sign return-sign"', profile_html)
        self.assertIn('href="/guild"', profile_html)
        for marker in ('name="real_name"', 'name="student_id"', 'id="email-form"', 'id="edit-email"'):
            self.assertIn(marker, profile_html)
        with self.client.get('/association/rewards.html') as resp:
            rewards_html = resp.get_data(as_text=True)
        self.assertNotIn('class="tavern-header"', rewards_html)
        self.assertIn('class="wood-sign return-sign"', rewards_html)
        self.assertNotIn('id="add-reward"', rewards_html)
        self.assertNotIn('id="mail"', rewards_html)
        self.assertNotIn('id="settings"', rewards_html)

    def test_profile_registration_fields_and_email_rebinding(self):
        old_mail = app_module.app.config['MAIL_SETTINGS'].copy()
        old_bypass = app_module.app.config.get('DEV_AUTH_BYPASS', False)
        admin = self._login_admin()
        try:
            with tempfile.TemporaryDirectory() as preview_dir:
                app_module.app.config['MAIL_SETTINGS'].update(
                    mode='preview',
                    base_url='http://127.0.0.1:8520',
                    sender='team@example.invalid',
                    preview_dir=preview_dir,
                )
                app_module.app.config['DEV_AUTH_BYPASS'] = True

                # 1. Register external user with real_name + student_id and edit profile fields
                reg_user = f'stu_{uuid4().hex[:8]}'
                reg_email = f'{reg_user}@example.invalid'
                self.assertEqual(self.client.post('/association/api/register', json={
                    'username': reg_user,
                    'nickname': '初始昵称',
                    'real_name': '张初一',
                    'student_id': '162310111',
                    'email': reg_email,
                    'password': 'student-password-99',
                    'code': '',
                }).status_code, 200)

                ext = app_module.app.test_client()
                self.assertEqual(ext.post('/login', json={
                    'username': reg_user, 'password': 'student-password-99', 'portal': 'association'
                }).status_code, 200)
                initial_profile = ext.get('/association/api/profile').get_json()
                self.assertEqual(initial_profile['real_name'], '张初一')
                self.assertEqual(initial_profile['student_id'], '162310111')
                self.assertEqual(initial_profile['email'], reg_email)
                self.assertEqual(initial_profile['account_type'], 'external')

                updated_profile = ext.post('/association/api/profile', json={
                    'nickname': '新星火昵称',
                    'real_name': '张进阶',
                    'student_id': '162310222',
                    'bio': '视觉组测试成员',
                }).get_json()
                self.assertEqual(updated_profile['nickname'], '新星火昵称')
                self.assertEqual(updated_profile['real_name'], '张进阶')
                self.assertEqual(updated_profile['student_id'], '162310222')
                hub_users = admin.get('/api/guild-hub/overview').get_json()['users']
                synced = next(u for u in hub_users if u['name'] == reg_user)
                self.assertEqual(synced['real_name'], '张进阶')
                self.assertEqual(synced['student_id'], '162310222')

                # 2. Email rebinding collision & same-email checks
                # Bypassed registration never verified the email, so the owner can still verify it.
                self.assertFalse(initial_profile['email_verified'])
                self.assertEqual(ext.post('/association/api/profile/email/code', json={'email': reg_email}).status_code, 200)
                self.assertEqual(ext.post('/association/api/profile/email/code', json={'email': self.email}).status_code, 409)
                internal_taken = f'mgr_taken_{uuid4().hex[:6]}@example.invalid'
                uname, pwd, _mid = self._create_internal_member(admin, role='member', email=internal_taken)
                self.assertEqual(ext.post('/association/api/profile/email/code', json={'email': internal_taken}).status_code, 409)

                # 3. Real code verification (turns off dev_bypass briefly to verify strict code + attempt increment)
                app_module.app.config['DEV_AUTH_BYPASS'] = False
                rebound_email = f'rebound_{uuid4().hex[:8]}@example.invalid'
                code_resp = ext.post('/association/api/profile/email/code', json={'email': rebound_email})
                self.assertEqual(code_resp.status_code, 200)
                self.assertNotIn('dev_code', code_resp.get_json())
                eml_files = sorted(Path(preview_dir).glob('guild-*.eml'), key=lambda p: p.stat().st_mtime)
                self.assertTrue(eml_files)
                import email, email.policy, re
                msg = email.message_from_bytes(eml_files[-1].read_bytes(), policy=email.policy.default)
                m = re.search(r'([0-9]{6})', msg.get_content())
                self.assertIsNotNone(m)
                real_code = m.group(1)
                wrong_code = '000000' if real_code != '000000' else '111111'
                self.assertEqual(ext.post('/association/api/profile/email/confirm', json={
                    'email': rebound_email, 'code': wrong_code
                }).status_code, 400)
                self.assertEqual(ext.post('/association/api/profile/email/confirm', json={
                    'email': rebound_email, 'code': real_code
                }).status_code, 200)
                verified = ext.get('/association/api/profile').get_json()
                self.assertEqual(verified['email'], rebound_email)
                self.assertTrue(verified['email_verified'])
                self.assertEqual(ext.post('/association/api/profile/email/code', json={'email': rebound_email}).status_code, 400)

                # Old email can no longer log in; new email succeeds
                self.assertEqual(app_module.app.test_client().post('/login', json={
                    'username': reg_email, 'password': 'student-password-99', 'portal': 'association'
                }).status_code, 400)
                self.assertEqual(app_module.app.test_client().post('/login', json={
                    'username': rebound_email, 'password': 'student-password-99', 'portal': 'association'
                }).status_code, 200)

                # 4. Internal Manager member can also edit profile student_id/real_name & rebind email cleanly
                app_module.app.config['DEV_AUTH_BYPASS'] = True
                mgr = app_module.app.test_client()
                self.assertTrue(mgr.post('/login', json={'username': uname, 'password': pwd, 'portal': 'internal'}).get_json()['ok'])
                mgr_prof = mgr.post('/association/api/profile', json={
                    'nickname': '队内昵称', 'real_name': '内部队员', 'student_id': '162410888', 'bio': '测试'
                }).get_json()
                self.assertEqual(mgr_prof['account_type'], 'internal')
                self.assertEqual(mgr_prof['student_id'], '162410888')
                mgr_new_email = f'mgr_new_{uuid4().hex[:6]}@example.invalid'
                mgr_code = mgr.post('/association/api/profile/email/code', json={'email': mgr_new_email})
                self.assertEqual(mgr_code.status_code, 202)
                mgr_confirm = mgr.post('/association/api/profile/email/confirm', json={'code': mgr_code.get_json()['dev_code']})
                self.assertEqual(mgr_confirm.status_code, 200)
                self.assertEqual(mgr.get('/association/api/profile').get_json()['email'], mgr_new_email)
        finally:
            app_module.app.config['MAIL_SETTINGS'] = old_mail
            app_module.app.config['DEV_AUTH_BYPASS'] = old_bypass
