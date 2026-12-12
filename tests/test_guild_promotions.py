"""Promotion crosses the two real SQLite stores through the same forms used by the browser."""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from textwrap import dedent
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from test_tasks import app_module
from common import DB_PATH
from modules.association import manager_bridge, promotion_storage, server


class GuildPromotionTests(unittest.TestCase):
    def setUp(self):
        self.app = app_module.app
        self.admin = self.app.test_client()
        self.admin.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})
        self.owner = 'guild_' + uuid4().hex[:12]
        self.external = self.app.test_client()
        self.email = self.owner + '@example.invalid'
        with closing(self.guild()) as db, db:
            server.new_user(db, self.owner, 'original-password', 'member', nickname='旧昵称',
                            real_name='测试姓名', student_id='2026001', email=self.email)
            self.file = db.execute('SELECT id FROM guild_files WHERE username=?', (self.owner,)).fetchone()[0]
            quest = db.execute("INSERT INTO quests(name,detail,mark,coins) VALUES('已完成','历史','控',80)").lastrowid
            db.execute("INSERT INTO progress VALUES(?,?,'done',1,80)", (self.owner, quest))
            self.item = db.execute("INSERT INTO rewards(title,price,mime,photo,stock) VALUES('测试奖赏',15,'image/png',X'00',5)").lastrowid
            for status, amount in [('approved', 30), ('pending', 20)]:
                self.order = db.execute("""INSERT INTO redemptions(member,reward,cost,request,created,status,mail)
                    VALUES(?,?,?,?,0,?,'sent')""", (self.owner, self.item, amount, status, status)).lastrowid
        self.quest = quest
        self.path = f'/guild/promotions/{self.file}'
        self.external.post('/login', json=dict(username=self.owner, password='original-password'))
        self.form = dict(username=self.owner, name='内部'+self.owner)
        self.password = 'original-password'

    def guild(self):
        db = sqlite3.connect(self.app.config['ASSOCIATION_DB'])
        db.row_factory = sqlite3.Row
        return db

    def form_data(self, **values):
        res = self.admin.get(self.path)
        self.assertEqual(res.status_code, 200, res.text[-1200:])
        token = re.search(r'name="token" value="([^"]+)"', res.text)[1]
        return dict(self.form, token=token) | values

    def confirm(self, data, client=None):
        return (client or self.admin).post(self.path + '/confirm', data=data)

    def post_while_disabled(self, client, path, data):
        with client.session_transaction() as session:
            mid = session['uid']
        waiting = Event()
        connect = manager_bridge.connect

        def observed_connection():
            db = connect()
            db.set_trace_callback(lambda sql: waiting.set() if sql == 'BEGIN IMMEDIATE' else None)
            return db

        with ThreadPoolExecutor(max_workers=1) as pool, closing(self.guild()) as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            try:
                with patch.object(manager_bridge, 'connect', observed_connection):
                    result = pool.submit(client.post, path, data=data)
                    self.assertTrue(waiting.wait(timeout=10), 'request did not reach guild lock')
                self.assertEqual(self.admin.post(f'/api/member/{mid}/toggle', json={}).status_code, 200)
            finally:
                blocker.rollback()
            return result.result(timeout=20)

    def test_close_rechecks_admin_after_waiting_for_guild_lock(self):
        login = dict(username='manager_'+self.owner, password='another-admin-password')
        self.assertEqual(self.admin.post('/api/member', json=dict(login, role='admin', name=login['username'])).status_code, 200)
        other = self.app.test_client()
        self.assertEqual(other.post('/login', json=login).status_code, 200)
        with closing(self.guild()) as db, db:
            quest = db.execute("INSERT INTO quests(name,detail,mark) VALUES('保留名额','说明','机')").lastrowid
            db.execute("INSERT INTO progress(name,quest,status,updated) VALUES(?,?,'taken',123)", (self.owner, quest))
        state = re.search(r'name="state" value="([^"]+)"', other.get(self.path).text)[1]
        response = self.post_while_disabled(other, f'{self.path}/close/{quest}', dict(reason='交接', state=state))
        self.assertEqual(response.status_code, 401)
        with closing(self.guild()) as db:
            self.assertEqual(db.execute('SELECT status FROM progress WHERE quest=?', (quest,)).fetchone()[0], 'taken')
            self.assertIsNone(db.execute('SELECT id FROM guild_closed_claims WHERE quest=?', (quest,)).fetchone())

    def test_archive_redeem_rechecks_account_after_waiting_for_guild_lock(self):
        self.assertEqual(self.confirm(self.form_data()).status_code, 200)
        self.external.post('/login', json=dict(username=self.owner, password=self.password))
        purchase = dict(id=self.item, price=15, key=uuid4().hex)
        response = self.post_while_disabled(self.external, '/account/tavern/redeem', purchase)
        self.assertEqual(response.status_code, 401)
        with closing(self.guild()) as db:
            self.assertEqual(server.rewards.balance(db, self.owner), 60)
            self.assertEqual(db.execute('SELECT stock FROM rewards WHERE id=?', (self.item,)).fetchone()[0], 5)
            self.assertIsNone(db.execute('SELECT id FROM redemptions WHERE request=?', (purchase['key'],)).fetchone())

    def test_receipt_history_permissions_and_redemption(self):
        group = self.admin.post('/api/groups', json={'name':self.owner}).json['id']
        page = self.admin.get(self.path)
        self.assertIn('旧昵称', page.text)
        self.assertIn('<strong>60 铜币', page.text)
        self.assertNotIn('确认码', page.text)
        self.assertNotIn('name="password"', page.text)
        token = self.form_data(group_ids=group)
        self.assertEqual(self.confirm(token).status_code, 200)
        self.assertEqual(self.confirm(token).status_code, 200)
        self.assertEqual(self.external.get('/association/api/me').status_code, 401)
        self.assertNotEqual(self.external.post('/login', json=dict(username=self.email,password='original-password')).status_code, 200)
        self.assertEqual(self.admin.post(f'/api/guild-hub/users/{self.file}/delete',
                                        json=dict(confirm_name=self.owner)).status_code, 404)
        self.assertNotIn(self.owner, [r['name'] for r in self.admin.get('/api/guild-hub/overview').json['users']])
        self.external.auto_onboard = False
        login = self.external.post('/login', json=dict(username=self.owner, password=self.password)).json
        self.assertEqual(login['account_type'], 'internal')
        self.assertFalse(login['must_change_password'])
        with closing(sqlite3.connect(DB_PATH)) as db:
            address, verified, stored = db.execute("""SELECT address,verified,password_hash FROM member_email
                JOIN members ON members.id=member_email.member_id WHERE username=?""", (self.owner,)).fetchone()
            self.assertEqual((address, verified), (self.email, 0))
            self.assertFalse(stored.startswith('guild-scrypt$'))
        self.external.post('/api/password', json={'old':self.password, 'new':'member-new-password'})
        self.assertIn('/account/tavern', self.external.get('/account').text)
        self.assertEqual(self.external.get('/api/account/profile').json['profile']['group_ids'], [group])
        self.assertEqual(self.external.get('/association/api/rewards').status_code, 403)
        self.assertEqual(self.admin.get('/account/tavern?member_id=1').status_code, 404)
        self.assertEqual(self.external.get(self.path).status_code, 403)
        archive = self.external.get('/account/tavern').text
        for value in ('旧昵称','已完成','转正补发 30', '当前可用 <strong>60', f'#{self.order}'):
            self.assertIn(value, archive)
        order_path = f'/api/guild-hub/redemptions/{self.order}'
        self.assertEqual(self.admin.post(order_path+'/approve', json={'revision':0}).status_code, 200)
        self.assertIn('当前可用 <strong>60', self.external.get('/account/tavern').text)
        purchase = dict(id=self.item, price=15, key=uuid4().hex)
        for _ in range(2):
            self.assertEqual(self.external.post('/account/tavern/redeem', data=purchase).status_code, 303)
        receipt = self.external.get('/account/tavern').text
        self.assertIn('已提交，待审核，当前可用 45 铜币', receipt)
        self.assertIn('当前可用 <strong>45', receipt)
        with closing(self.guild()) as db:
            latest = db.execute('SELECT * FROM redemptions WHERE member=? AND request=?',(self.owner,purchase['key'])).fetchone()
            self.assertEqual(latest['status'],'pending')
            self.assertEqual(db.execute("SELECT count(*) FROM guild_audit_logs WHERE action='promote' AND target=?",(self.owner,)).fetchone()[0],1)
        self.assertEqual(self.admin.post(f"/api/guild-hub/redemptions/{latest['id']}/cancel",
                                        json={'revision':0,'reason':'测试撤销'}).status_code,200)
        self.assertIn('当前可用 <strong>60', self.external.get('/account/tavern').text)

    def test_verified_email_and_original_password_can_sign_in(self):
        with closing(self.guild()) as db, db:
            db.execute("UPDATE users SET email_verified=1 WHERE name=?", (self.owner,))
        self.assertEqual(self.confirm(self.form_data()).status_code, 200)
        login = self.external.post('/login', json=dict(username=self.email, password=self.password))
        self.assertEqual(login.json['account_type'], 'internal')
        self.assertIn('2026001', self.external.get('/account/tavern').text)

    def test_promoted_member_roundtrip_with_pending_order_and_fixed_payout(self):
        from deploy.consistent_snapshot import create_snapshot, restore_snapshot
        from deploy.update_release import DATA_PATHS, migration_environment
        from modules.funds import FUNDS_DB

        # Exercise approval itself before changing the advertised reward.
        with closing(self.guild()) as db, db:
            db.execute("UPDATE progress SET status='submitted', awarded_coins=NULL WHERE name=? AND quest=?",
                       (self.owner, self.quest))
            sid = db.execute("""INSERT INTO submissions(name,quest,note,mime,image)
                VALUES(?,?,'验收','image/png',X'01')""", (self.owner, self.quest)).lastrowid
        overview = self.admin.get('/api/guild-hub/overview').json
        delivery = next(d for d in overview['deliveries'] if d['submission'] == sid)
        quest = next(q for q in overview['quests'] if q['id'] == self.quest)
        self.assertEqual(self.admin.post(f'/api/guild-hub/deliveries/{sid}/approve',
                                       json={'revision': delivery['revision']}).json['coins'], 80)
        self.assertEqual(self.confirm(self.form_data()).status_code, 200)
        edit = dict(name='已完成', detail='历史', mark='控', coins=5, capacity=1, revision=quest['revision'])
        self.assertEqual(self.admin.post(f'/api/guild-hub/quests/{self.quest}/edit', json=edit).status_code, 200)

        with closing(self.guild()) as db:
            self.assertEqual(server.rewards.balance(db, self.owner), 60)

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / 'offline'
            for live, relative in [(DB_PATH, DATA_PATHS['PROGRESS_DB']),
                                   (FUNDS_DB, 'data/funds/funds.db'),
                                   (self.app.config['ASSOCIATION_DB'], 'data/association/guild.sqlite3')]:
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(live)) as reader, closing(sqlite3.connect(target)) as writer:
                    reader.backup(writer)
            # Model an upgrade from the legacy schema in the offline copy. Its
            # approval history still contains the original 80-coin payment.
            offline_guild = source / 'data/association/guild.sqlite3'
            with closing(sqlite3.connect(offline_guild)) as db, db:
                db.execute('ALTER TABLE progress DROP COLUMN awarded_coins')
            shutil.copyfile(os.environ['PROGRESS_SECRET_PATH'], source / 'secret.key')
            archive = base / 'snapshot.zip'
            restored = base / 'restore'
            with patch('deploy.consistent_snapshot.service_is_active', return_value=False):
                create_snapshot(source, archive, offline_confirmed=True)
            restore_snapshot(archive, restored)
            # Boot a new process with the updater's actual staging environment.
            env = migration_environment(os.environ, restored)
            probe = dedent("""
                import sqlite3, sys
                from pathlib import Path
                from app import app
                owner, password, order, directory = sys.argv[1:]
                guild = Path(directory) / 'data/association/guild.sqlite3'
                assert Path(app.config['ASSOCIATION_DB']) == guild
                def post(client, url, **payload):
                    token = client.get('/api/csrf').json['csrf_token']
                    return client.post(url, json=payload, headers={'X-CSRF-Token':token})
                member = app.test_client()
                assert post(member, '/login', username=owner, password=password).json['ok']
                assert post(member, '/api/password', old=password, new=password+'-new').json['ok']
                page = member.get('/account/tavern')
                assert page.status_code == 200
                for value in ('旧昵称','已完成','转正补发 30','当前可用 <strong>60','#'+order):
                    assert value in page.text, value
                admin = app.test_client()
                assert post(admin, '/login', username='admin', password='ci-test-password-only').json['ok']
                assert post(admin, f'/api/guild-hub/redemptions/{order}/approve', revision=0).status_code == 200
                assert '当前可用 <strong>60' in member.get('/account/tavern').text
                with sqlite3.connect(guild) as db:
                    assert db.execute('SELECT member,cost,status FROM redemptions WHERE id=?',
                                      (order,)).fetchone() == (owner,20,'approved')
                    assert db.execute('SELECT awarded_coins,q.coins FROM progress p JOIN quests q ON q.id=p.quest WHERE p.name=?',
                                      (owner,)).fetchone() == (80,5)
            """)
            completed = subprocess.run([sys.executable, '-c', probe, self.owner, self.password,
                                        str(self.order), str(restored)], env=env, capture_output=True,
                                       text=True, cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(completed.returncode, 0, completed.stderr)
            with closing(sqlite3.connect(offline_guild)) as db:
                self.assertNotIn('awarded_coins', [r[1] for r in db.execute('PRAGMA table_info(progress)')])
        with closing(self.guild()) as db:
            self.assertEqual(db.execute('SELECT status FROM redemptions WHERE id=?',
                                        (self.order,)).fetchone()[0], 'pending')

    def test_close_unfinished_and_stale_form(self):
        token = self.form_data()
        with closing(self.guild()) as db, db:
            quest = db.execute("INSERT INTO quests(name,detail,mark,status) VALUES('撤回委托','旧','控','withdrawn')").lastrowid
            db.execute("INSERT INTO progress VALUES(?,?,'submitted',123,NULL)",(self.owner,quest))
            db.execute("""INSERT INTO submissions(name,quest,note,image,mime) VALUES(?,?,'交付说明',X'0102','image/png')""",
                       (self.owner,quest))
        self.assertEqual(self.confirm(token).status_code,409)
        blocked = self.admin.get(self.path)
        self.assertIn('个未结委托',blocked.text)
        self.assertIn(f'#deliveries?file_id={self.file}"', blocked.text)
        self.assertNotIn('name="token"',blocked.text)
        close = self.path + '/close/' + str(quest)
        conflict = self.admin.post(close,data={'reason':'无法继续','state':'taken/123'})
        self.assertEqual(conflict.status_code,409)
        self.assertIn('data-promotion-input', conflict.text)
        self.assertNotIn('data-resubmitted=', conflict.text)
        self.assertNotIn('name="token"', conflict.text)
        self.assertEqual(self.admin.post(close,data={'reason':'无法继续','state':'submitted/123'}).status_code,409)
        self.assertNotIn('手动结案</summary>', blocked.text)
        with closing(self.guild()) as db, db:
            db.execute("UPDATE progress SET status='taken',updated=124 WHERE name=? AND quest=?", (self.owner,quest))
            db.execute("UPDATE submissions SET review_status='rejected' WHERE name=? AND quest=?", (self.owner,quest))
        state = re.search(r'name="state" value="([^"]+)"', self.admin.get(self.path).text)[1]
        self.assertEqual(self.admin.post(close,data={'reason':'无法继续','state':state}).status_code,303)
        token = self.form_data()
        purchase = self.external.post('/association/api/rewards/redeem',json={'id':self.item,'price':15,'request':'while-previewing'})
        self.assertEqual(purchase.status_code,200)
        self.assertEqual(self.confirm(token).status_code,409)
        self.assertEqual(self.confirm(self.form_data(username=self.owner+'_new')).status_code,200)
        self.external.post('/login',json=dict(username=self.owner+'_new',password=self.password))
        archive = self.external.get('/account/tavern')
        self.assertIn('无法继续',archive.text)
        self.assertIn('交付说明',archive.text)
        link = re.search(r'href="(/account/tavern/attachments/closed/\d+)"',archive.text)[1]
        self.assertEqual(self.external.get(link).data,b'\x01\x02')
        self.assertEqual(self.admin.get(link).status_code,404)

    def test_external_claims_only_unsubmitted_or_rejected_can_be_cancelled(self):
        path = f'/api/guild-hub/users/{self.file}/claims'
        with closing(self.guild()) as db, db:
            for state in ('taken', 'rejected', 'pending'):
                quest = db.execute("INSERT INTO quests(name,detail,mark) VALUES(?,'说明','视')", (state,)).lastrowid
                db.execute("INSERT INTO progress VALUES(?,?,?,?,NULL)",
                           (self.owner, quest, 'submitted' if state == 'pending' else 'taken', 123))
                if state != 'taken':
                    db.execute("""INSERT INTO submissions(name,quest,note,image,mime,review_status)
                                VALUES(?,?,'原交付',X'0102','image/png',?)""", (self.owner, quest, state))
        tasks = self.admin.get(path).json['tasks']
        self.assertEqual({t['name'] for t in tasks if t['cancellable']}, {'taken','rejected'})
        self.assertNotEqual(self.external.get(path).status_code, 200)
        for task in tasks:
            url = path + '/' + str(task['quest']) + '/cancel'
            body = dict(name=self.owner, state=task['state'], reason='取消测试')
            self.assertNotEqual(self.external.post(url, json=body).status_code, 200)
            expected = 200 if task['name'] in ('taken', 'rejected') else 409
            self.assertEqual(self.admin.post(url, json=body).status_code, expected)
        updated = self.admin.get(path).json
        self.assertEqual({t['status'] for t in updated['tasks']}, {'done','submitted'})
        self.assertEqual(len(updated['closed']), 2)
        self.assertTrue(any(t['has_image'] and t['note'] == '原交付' for t in updated['closed']))

    def test_racing_admins_share_one_credit(self):
        other = self.app.test_client()
        other.post('/login',json=dict(username='admin',password='ci-test-password-only'))
        tokens = [self.form_data(),self.form_data()]
        barrier = Barrier(2)
        def submit(client, token):
            barrier.wait(timeout=10)
            return self.confirm(token,client).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(submit,client,t) for client,t in zip((self.admin,other),tokens)]
            self.assertEqual(sorted(j.result() for j in jobs),[200,409])
        with closing(self.guild()) as db:
            self.assertEqual(db.execute('SELECT SUM(bonus) FROM guild_promotions WHERE file_id=?',(self.file,)).fetchone()[0],30)

    def test_interrupted_transfer_finishes_before_next_login(self):
        token = self.form_data(username=self.owner+'_new')
        with patch.object(promotion_storage,'apply_receipt',side_effect=RuntimeError('synthetic interruption')):
            with patch.dict(self.app.config, PROPAGATE_EXCEPTIONS=False):
                self.assertEqual(self.confirm(token).status_code,500)
        self.assertEqual(self.external.get('/association/api/me').status_code,401)
        self.assertEqual(self.confirm(token).status_code,200)
        with closing(sqlite3.connect(DB_PATH)) as db:
            self.assertEqual(db.execute('SELECT count(*),min(applied) FROM guild_transfers WHERE file_id=?',(self.file,)).fetchone(),(1,1))
        with closing(self.guild()) as db:
            self.assertEqual(db.execute('SELECT SUM(bonus) FROM guild_promotions WHERE file_id=?',(self.file,)).fetchone()[0],30)

    def test_manager_handoff_does_not_grant_roles_or_complete_promotions(self):
        manager = self.app.test_client()
        login = dict(username=self.owner + '_manager', password='manager-password')
        created = self.admin.post('/api/member', json=dict(login, name='项管', role='manager')).json
        manager.post('/login', json=login)
        self.assertEqual(manager.get(self.path).status_code, 403)
        self.assertEqual(self.confirm(self.form_data(), manager).status_code, 403)
        self.assertEqual(manager.post(f"/api/member/{created['id']}/role", json={'role':'reserve'}).status_code, 403)
        self.assertEqual(self.external.get('/association/api/me').status_code, 200)

    def test_guarded_candidates_and_stale_credentials(self):
        self.assertEqual(self.confirm(self.form_data(username='admin')).status_code, 409)
        self.assertEqual(self.confirm(self.form_data(group_ids=999999)).status_code, 409)
        self.assertEqual(self.confirm(dict(self.form, token='invalid')).status_code, 409)
        token = self.form_data()
        with closing(self.guild()) as db, db:
            db.execute("UPDATE users SET salt=? WHERE name=?", (uuid4().hex, self.owner))
        self.assertEqual(self.confirm(token).status_code, 409)
        token = self.form_data()
        for role, banned in [('reader',0),('admin',0),('member',1)]:
            with closing(self.guild()) as db, db:
                db.execute('UPDATE users SET role=?,is_banned=? WHERE name=?',(role,banned,self.owner))
            self.assertEqual(self.confirm(token).status_code,409)
        with closing(sqlite3.connect(DB_PATH)) as db:
            self.assertIsNone(db.execute('SELECT id FROM members WHERE username=?',(self.owner,)).fetchone())

    def test_same_nickname_and_prior_internal_name_require_independent_checks(self):
        # A renamed or replaced login must not change the selected stable file.
        second = self.owner + '_other'
        with closing(self.guild()) as db, db:
            server.new_user(db, second, 'other-original-password', 'member', nickname='旧昵称')
            other_file = db.execute('SELECT id FROM guild_files WHERE username=?', (second,)).fetchone()[0]
        wrong_file = self.admin.post(f'/guild/promotions/{other_file}/confirm', data=self.form_data())
        self.assertEqual(wrong_file.status_code, 409)
        name = self.form['name']
        self.admin.post('/api/member', json=dict(username=second+'_internal', name=name))
        conflict = self.confirm(self.form_data(distinct_people='yes'))
        self.assertEqual(conflict.status_code, 409)
        token = re.search(r'name="token" value="([^"]+)"', conflict.text)[1]
        res = self.confirm(dict(self.form, token=token, distinct_people='yes'))
        self.assertEqual(res.status_code, 200)
        other = self.app.test_client()
        other.post('/login', json=dict(username=second,password='other-original-password'))
        self.assertEqual(other.get('/association/api/profile').json['balance'], 0)
        with closing(self.guild()) as db:
            self.assertIsNone(db.execute('SELECT member_id FROM guild_promotions WHERE file_id=?', (other_file,)).fetchone())

    def test_conflict_matches_external_and_proposed_names(self):
        real, proposed = self.owner + '实名', self.owner + '拟用名'
        with closing(self.guild()) as db, db:
            db.execute('UPDATE users SET real_name=? WHERE name=?', (real, self.owner))
        for suffix, name in [('a', real), ('b', proposed)]:
            self.assertTrue(self.admin.post('/api/member', json=dict(username=self.owner+suffix, name=name)).json['ok'])
        preview = self.confirm(self.form_data(name=proposed))
        self.assertIn('data-resubmitted="1"', preview.text)
        self.assertIn(f'value="{proposed}"', preview.text)
        self.assertIn('匹配酒馆实名', preview.text)
        self.assertIn('匹配拟用姓名', preview.text)
        self.assertIn(self.owner+'a', preview.text)
        self.assertIn(self.owner+'b', preview.text)
        self.assertEqual(self.confirm(self.form_data(name=self.owner+'不同姓名')).status_code, 409)
        shared = self.admin.get(self.path)
        self.assertEqual(shared.text.count('匹配酒馆实名、拟用姓名'), 1)

    def test_legacy_file_backfill_is_repeatable_and_survives_username_change(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE users(name TEXT PRIMARY KEY)')
            db.execute("INSERT INTO users VALUES('before_upgrade')")
            db.executescript(promotion_storage.SCHEMA)
            old_id = db.execute('SELECT id FROM guild_files').fetchone()[0]
            db.executescript(promotion_storage.SCHEMA)
            db.execute("UPDATE users SET name='renamed'")
            self.assertEqual(db.execute('SELECT id,username FROM guild_files').fetchall(), [(old_id, 'renamed')])
            db.execute("DELETE FROM users WHERE name='renamed'")
            db.execute("INSERT INTO users VALUES('renamed')")
            self.assertNotEqual(db.execute('SELECT id FROM guild_files').fetchone()[0], old_id)
