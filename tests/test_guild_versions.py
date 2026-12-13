"""Only the exact guild record an operator inspected may be mutated."""
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from test_tasks import app_module, set_permissions
from test_association_login import _tiny_png_b64
from modules.association import guild_hub, guild_identity, server

HUB = '/api/guild-hub'
TAVERN = '/association/api'
QUEST = dict(name='版本回归', detail='首版说明', coins=20, mark='机', capacity=1)


class GuildVersionTests(unittest.TestCase):
    def setUp(self):
        self.admin = app_module.app.test_client()
        self.ok(self.admin.post('/login', json=dict(username='admin', password='ci-test-password-only')))
        self.name = 'ext/' + uuid4().hex[:12]
        self.user = self.create_user(self.name)
        self.account = f"{HUB}/users/{self.user['file_id']}"
        self.external = app_module.app.test_client()
        self.ok(self.external.post('/login', json=dict(username=self.name, password='tavern-test-password',
                                                       portal='association')))

    def ok(self, response):
        self.assertEqual(response.status_code, 200, response.get_json(silent=True))
        return response.json

    def overview(self, section):
        return self.ok(self.admin.get(HUB + '/overview'))[section]

    def create_user(self, name):
        self.ok(self.admin.post(HUB + '/users', json=dict(username=name, password='tavern-test-password')))
        return next(u for u in self.overview('users') if u['name'] == name)

    def create_quest(self):
        return self.ok(self.admin.post(HUB + '/quests', json=QUEST))['id']

    def quest(self, qid):
        return next(q for q in self.overview('quests') if q['id'] == qid)

    def action(self, qid, action, **values):
        self.ok(self.external.post(TAVERN + '/action', json=dict(id=qid, action=action, **values)))

    def test_management_writes_check_grant_and_session_after_waiting_for_guild_lock(self):
        name = 'guild_staff_' + uuid4().hex[:12]
        login = dict(username=name, password='staff-test-password')
        mid = self.ok(self.admin.post('/api/member', json=dict(login, name=name, role='member')))['id']
        staff = app_module.app.test_client()
        self.ok(staff.post('/login', json=login))
        connect = guild_hub._connect
        waiting = Event()

        def observed_connection():
            db = connect()
            db.set_trace_callback(lambda sql: waiting.set() if sql == 'BEGIN IMMEDIATE' else None)
            return db

        with ThreadPoolExecutor(max_workers=1) as pool, closing(sqlite3.connect(
                app_module.app.config['ASSOCIATION_DB'])) as blocker:
            for revoke_grant in (True, False):
                self.ok(set_permissions(self.admin, mid, ['guild.manage']))
                waiting.clear()
                blocker.execute('BEGIN IMMEDIATE')
                try:
                    with patch.object(guild_hub, '_connect', observed_connection):
                        write = pool.submit(staff.post, HUB + '/quests', json=dict(QUEST, name=name))
                        self.assertTrue(waiting.wait(timeout=10), 'write did not reach the guild lock')
                    if revoke_grant:
                        self.ok(set_permissions(self.admin, mid, []))
                    else:
                        self.ok(self.admin.post(f'/api/member/{mid}/toggle', json={}))
                finally:
                    blocker.rollback()
                self.assertEqual(write.result(timeout=20).status_code, 403 if revoke_grant else 401)
        self.assertFalse(any(q['name'] == name for q in self.overview('quests')))
        self.assertFalse(any(log['actor_id'] == mid for log in self.overview('logs')))

    def test_same_second_replacements_and_reward_edits_invalidate_both_review_actions(self):
        clock = SimpleNamespace(time=lambda: 1760000000)
        qid = self.create_quest()
        self.action(qid, 'take')
        with patch.object(server, 'time', clock), patch.object(guild_hub, 'time', clock):
            previous = []
            for index in range(3):
                self.action(qid, 'deliver', note='同一段说明', image=_tiny_png_b64((index, 1, 2)))
                d = next(row for row in self.overview('deliveries') if row['quest_id'] == qid)
                sid = d['submission']
                self.assertEqual(d['file_id'], self.user['file_id'])
                self.assertEqual(d, self.ok(self.admin.get(f'{HUB}/submissions/{sid}'))['delivery'])
                path = f'{HUB}/deliveries/{sid}'
                for stale in previous:
                    self.assertEqual(stale['submission'], sid)
                    self.assertEqual(stale['submitted_at'], d['submitted_at'])
                    self.assertNotEqual(stale['revision'], d['revision'])
                    for action in ('approve', 'reject'):
                        response = self.admin.post(path + '/' + action,
                                                   json=dict(revision=stale['revision'], reason='旧意见'))
                        self.assertEqual(response.status_code, 409)
                        self.assertIn('重新核对', response.json['error'])
                previous.append(d)
                if index < 2:
                    self.ok(self.admin.post(path + '/reject', json=dict(revision=d['revision'], reason='重新提交')))
        self.ok(self.admin.post(f'{HUB}/quests/{qid}/edit',
                                json=dict(QUEST, coins=200, revision=self.quest(qid)['revision'])))
        for payload in ({}, dict(revision=d['revision'])):
            self.assertEqual(self.admin.post(path + '/approve', json=payload).status_code, 409)
            self.assertEqual(self.admin.post(path + '/reject', json=dict(payload, reason='旧意见')).status_code, 409)
        self.assertEqual(self.external.get(TAVERN + '/profile').json['balance'], 0)
        current = self.ok(self.admin.get(f'{HUB}/submissions/{sid}'))['delivery']
        self.assertEqual((current['progress_status'], current['coins']), ('submitted', 200))
        payload = dict(revision=current['revision'])
        self.assertEqual(self.ok(self.admin.post(path + '/approve', json=payload))['coins'], 200)
        self.assertEqual(self.admin.post(path + '/approve', json=payload).status_code, 409)
        self.assertEqual(self.external.get(TAVERN + '/profile').json['balance'], 200)

    def test_admins_cannot_overwrite_quest_edits_and_state(self):
        name = 'guild_admin_' + uuid4().hex[:12]
        login = dict(username=name, password='admin-test-password')
        self.ok(self.admin.post('/api/member', json=dict(login, name=name, role='admin')))
        other = app_module.app.test_client()
        self.ok(other.post('/login', json=login))
        qid = self.create_quest()
        path = f'{HUB}/quests/{qid}'
        before = self.quest(qid)
        barrier = Barrier(2)

        def edit(client, values):
            barrier.wait(timeout=15)
            return client.post(path + '/edit', json=dict(QUEST, revision=before['revision'], **values))

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(edit, self.admin, dict(coins=35))
            b = pool.submit(edit, other, dict(detail='新版说明'))
            first, second = a.result(timeout=25), b.result(timeout=25)
        self.assertEqual(sorted([first.status_code, second.status_code]), [200, 409])
        current = self.quest(qid)
        self.assertEqual((current['coins'], current['detail']),
                         (35, '首版说明') if first.status_code == 200 else (20, '新版说明'))
        for payload in ({}, {'revision': before['revision']}, {'revision': True}):
            self.assertEqual(other.post(path + '/withdraw', json=payload).status_code, 409)
        self.ok(other.post(path + '/withdraw', json=dict(revision=current['revision'])))
        self.assertEqual(self.admin.post(path + '/restore', json=dict(revision=current['revision'])).status_code, 409)
        self.ok(self.admin.post(path + '/restore', json=dict(revision=self.quest(qid)['revision'])))
        self.assertEqual(other.post(TAVERN + '/capacity', json=dict(id=qid, capacity=4,
                                                                   revision=current['revision'])).status_code, 409)
        self.ok(other.post(TAVERN + '/capacity', json=dict(id=qid, capacity=4, revision=self.quest(qid)['revision'])))

        # Approving and rejecting the same delivery compete for one version.
        self.action(qid, 'take')
        self.action(qid, 'deliver', note='交付材料', image=_tiny_png_b64())
        current = next(d for d in self.overview('deliveries') if d['quest_id'] == qid)

        def review(client, action):
            barrier.wait(timeout=15)
            return client.post(f"{HUB}/deliveries/{current['submission']}/{action}",
                               json=dict(revision=current['revision'], reason='请补充材料'))

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(review, self.admin, 'approve'), pool.submit(review, other, 'reject')
            first, second = a.result(timeout=25), b.result(timeout=25)
        self.assertEqual(sorted([first.status_code, second.status_code]), [200, 409])
        reviews = [row['action'] for row in self.ok(self.admin.get(path + '/history'))['history']
                   if row['action'] in ('approve', 'reject')]
        self.assertEqual(reviews, ['approve' if first.status_code == 200 else 'reject'])
        self.assertEqual(self.ok(self.external.get(TAVERN + '/profile'))['balance'],
                         current['coins'] if first.status_code == 200 else 0)

    def test_retaking_in_same_second_invalidates_both_old_close_forms(self):
        qid = self.create_quest()
        path = f'{self.account}/claims/{qid}/cancel'
        with patch.object(server, 'time', SimpleNamespace(time=lambda: 1760000000)):
            self.action(qid, 'take')
            claim = self.quest(qid)['claims'][0]
            payload = dict(reason='交接', name=self.name, state=claim['state'])
            self.ok(self.admin.post(path, json=payload))
            self.action(qid, 'take')
            current = self.ok(self.admin.get(self.account + '/claims'))['tasks'][0]
            self.assertEqual(current['updated'], claim['updated'])
            self.assertNotEqual(current['state'], claim['state'])
            self.assertEqual(self.admin.post(path, json=payload).status_code, 409)
            promote = f"/guild/promotions/{self.user['file_id']}/close/{qid}"
            self.assertEqual(self.admin.post(promote, data=payload).status_code, 409)
            self.ok(self.admin.post(path, json=dict(payload, state=current['state'])))

    def test_rename_and_reuse_reject_stale_file_or_revision_on_every_action(self):
        new_name = self.name + '/renamed'
        self.ok(self.admin.post(self.account + '/rename', json=dict(revision=self.user['revision'], new_name=new_name)))
        replacement = self.create_user(self.name)
        self.assertNotEqual(self.user['file_id'], replacement['file_id'])
        for target in (self.account, f"{HUB}/users/{replacement['file_id']}"):
            for action, data in [('role', dict(role='reader')), ('ban', dict(banned=True)),
                                 ('reset-password', {}), ('email', dict(email='new@example.invalid')),
                                 ('rename', dict(new_name='unrelated')), ('delete', dict(confirm_name=self.name))]:
                with self.subTest(target=target, action=action):
                    path = target + '/' + action
                    self.assertEqual(self.admin.post(path, json=data).status_code, 409)
                    self.assertEqual(self.admin.post(path, json=dict(data, revision=self.user['revision'])).status_code, 409)
        stale = dict(role='reader', file_id=self.user['file_id'], name=self.name, revision=self.user['revision'])
        self.assertEqual(self.admin.post(TAVERN + '/role', json=stale).status_code, 409)
        users = {row['name']: row for row in self.overview('users')}
        self.assertEqual(users[self.name], replacement)
        self.assertEqual(users[new_name]['role'], 'member')
        self.ok(self.admin.post(self.account + '/role', json=dict(role='reader', revision=users[new_name]['revision'])))
        users = {row['name']: row for row in self.overview('users')}
        self.assertEqual(users[new_name]['role'], 'reader')
        self.assertEqual(users[self.name], replacement)
        # Rename the original file back to its first name. The old record must
        # stay stale even though both visible fields match the original again.
        self.ok(self.admin.post(f"{HUB}/users/{replacement['file_id']}/rename",
                                json=dict(new_name=self.name+'/other', revision=replacement['revision'])))
        self.ok(self.admin.post(self.account + '/rename',
                                json=dict(new_name=self.name, revision=users[new_name]['revision'])))
        fresh = next(row for row in self.overview('users') if row['file_id'] == self.user['file_id'])
        self.ok(self.admin.post(self.account + '/role', json=dict(role='member', revision=fresh['revision'])))
        self.assertEqual(self.admin.post(self.account + '/delete',
                                         json=dict(confirm_name=self.name, revision=self.user['revision'])).status_code, 409)

    def test_profile_and_legacy_writes_advance_account_revision(self):
        self.ok(self.external.post(TAVERN + '/profile', json=dict(nickname='新昵称', bio='')))
        old = dict(role='reader', revision=self.user['revision'])
        self.assertEqual(self.admin.post(self.account + '/role', json=old).status_code, 409)
        fresh = next(u for u in self.ok(self.admin.get(TAVERN + '/admin'))['users'] if u['name'] == self.name)
        self.ok(self.admin.post(TAVERN + '/role', json=dict(fresh, role='reader')))
        self.assertEqual(self.admin.post(self.account + '/ban',
                                         json=dict(revision=fresh['revision'], banned=True)).status_code, 409)

    def test_numeric_username_cannot_be_interpreted_as_a_different_file(self):
        numeric = self.create_user(str(self.user['file_id']).zfill(9))
        old_path = f"{HUB}/users/{numeric['name']}/role"
        for payload in (dict(role='reader'), dict(role='reader', revision=numeric['revision'])):
            self.assertEqual(self.admin.post(old_path, json=payload).status_code, 409)
        self.assertEqual(next(u for u in self.overview('users') if u['name'] == self.name), self.user)


class GuildVersionUpgradeTests(unittest.TestCase):
    def test_standalone_member_flow_creates_files_without_manager(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = server.initialize(Path(tmp))
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                server.new_user(db, 'guest', 'standalone-password', 'member')
                file_id = guild_identity.file_id(db, 'guest')
                qid = db.execute("INSERT INTO quests(name,detail,mark,coins) VALUES('独立','说明','控',5)").lastrowid
                server.member_action(db, '/api/action', dict(id=qid, action='take'), 'guest', 'member')
                delivered = server.member_action(db, '/api/action',
                                                dict(id=qid, action='deliver', note='提交', image=_tiny_png_b64()),
                                                'guest', 'member')
                self.assertEqual(delivered['status'], 'submitted')
                with self.assertRaises(server.Problem) as exc:
                    server.member_action(db, '/api/admin', None, 'guest', 'admin')
                self.assertEqual(exc.exception.status, 403)
            server.initialize(Path(tmp))
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT status FROM progress WHERE file_id=?", (file_id,)).fetchone(),
                                 ('submitted',))

    def test_upgrade_preserves_existing_rows_and_revisions_on_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'guild.sqlite3'
            tables = ('users', 'quests', 'submissions')
            with closing(sqlite3.connect(path)) as db, db:
                server._create_schema(db)
                db.executescript("""
                    INSERT INTO users(name,salt,hash) VALUES('legacy','11','22');
                    INSERT INTO quests(name,detail,mark,coins) VALUES('旧委托','已交付','控',80);
                    CREATE TABLE guild_files(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL);
                    INSERT INTO guild_files(id,username) VALUES(42,'legacy');
                    CREATE TABLE manager_identities(member_id INTEGER PRIMARY KEY, owner TEXT UNIQUE NOT NULL);
                    INSERT INTO manager_identities VALUES(7,'Manager#7');
                    INSERT INTO progress(name,quest,status,updated) VALUES('legacy',1,'done',10),('Manager#7',1,'taken',10);
                    INSERT INTO redemptions(member,reward,cost,created,request,status) VALUES('legacy',1,20,10,'original','pending');
                    INSERT INTO submissions(id,name,quest,note,mime,image)
                        VALUES(3,'legacy',1,'旧材料','image/png',X'01'),(9,'Manager#7',1,'旧材料','image/png',X'01');
                    DELETE FROM submissions WHERE id=9;
                """)
            server.initialize(Path(tmp))
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('PRAGMA recursive_triggers=ON')
                for table in tables:
                    self.assertEqual(db.execute(f'SELECT revision FROM {table}').fetchone()[0], 0)
                    column = 'note' if table == 'submissions' else 'name'
                    db.execute(f'UPDATE {table} SET {column}={column}')
            server.initialize(Path(tmp))
            with closing(sqlite3.connect(path)) as db:
                for table in tables:
                    self.assertEqual(db.execute(f'SELECT revision FROM {table}').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT name,coins FROM quests').fetchone(), ('旧委托', 80))
                self.assertEqual(db.execute('SELECT id,file_id,note,image FROM submissions').fetchone(),
                                 (3, 42, '旧材料', b'\x01'))
                self.assertEqual(db.execute('SELECT file_id,cost,status,request FROM redemptions').fetchone(),
                                 (42, 20, 'pending', 'original'))
                self.assertEqual(server.rewards.balance(db, 42), 60)
                manager_file = guild_identity.file_id(db, 'Manager#7')
                self.assertEqual(db.execute("SELECT file_id FROM progress WHERE status='taken'").fetchone(), (manager_file,))
                self.assertEqual(db.execute("SELECT seq FROM sqlite_sequence WHERE name='submissions'").fetchone(), (9,))
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
