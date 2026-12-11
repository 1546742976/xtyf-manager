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
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from test_tasks import app_module
from common import DB_PATH
from modules.association import promotion_storage, server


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
        self.code = self.external.post('/association/api/promotion-proof', json={}).json['code']
        self.form = dict(username=self.owner, name='内部'+self.owner, method='code', evidence=self.code)
        self.password = 'initial-promotion-password'

    def guild(self):
        db = sqlite3.connect(self.app.config['ASSOCIATION_DB'])
        db.row_factory = sqlite3.Row
        return db

    def preview(self, **values):
        res = self.admin.post(self.path, data=self.form | values)
        self.assertEqual(res.status_code, 200, res.text[-1200:])
        return re.search(r'name="token" value="([^"]+)"', res.text)[1]

    def confirm(self, token, client=None):
        return (client or self.admin).post(self.path + '/confirm',
                                           data=dict(token=token, password=self.password, verified='yes'))

    def test_receipt_history_permissions_and_redemption(self):
        group = self.admin.post('/api/groups', json={'name':self.owner}).json['id']
        page = self.admin.get(self.path)
        self.assertIn('旧昵称', page.text)
        snapshot = self.admin.post(self.path, data=self.form | dict(group_ids=group))
        self.assertIn('转正后可用 <strong>60 铜币', snapshot.text)
        token = re.search(r'name="token" value="([^"]+)"', snapshot.text)[1]
        self.assertEqual(self.confirm(token).status_code, 200)
        self.assertEqual(self.confirm(token).status_code, 200)
        self.assertEqual(self.external.get('/association/api/me').status_code, 401)
        self.assertNotEqual(self.external.post('/login', json=dict(username=self.email,password='original-password')).status_code, 200)
        self.assertEqual(self.admin.post('/api/guild-hub/users/'+self.owner+'/delete',
                                        json=dict(confirm_name=self.owner)).status_code, 404)
        self.assertNotIn(self.owner, [r['name'] for r in self.admin.get('/api/guild-hub/overview').json['users']])
        self.external.auto_onboard = False
        self.assertTrue(self.external.post('/login', json=dict(username=self.owner,password=self.password)).json['must_change_password'])
        self.assertEqual(self.external.get('/account/tavern').location, '/account')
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
        self.assertEqual(self.admin.post(f'/api/guild-hub/deliveries/{sid}/approve', json={}).json['coins'], 80)
        self.assertEqual(self.confirm(self.preview()).status_code, 200)
        edit = dict(name='已完成', detail='历史', mark='控', coins=5, capacity=1)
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

    def test_close_unfinished_and_stale_preview(self):
        token = self.preview()
        with closing(self.guild()) as db, db:
            quest = db.execute("INSERT INTO quests(name,detail,mark,status) VALUES('撤回委托','旧','控','withdrawn')").lastrowid
            db.execute("INSERT INTO progress VALUES(?,?,'submitted',123,NULL)",(self.owner,quest))
            db.execute("""INSERT INTO submissions(name,quest,note,image,mime) VALUES(?,?,'交付说明',X'0102','image/png')""",
                       (self.owner,quest))
        self.assertEqual(self.confirm(token).status_code,409)
        blocked = self.admin.post(self.path, data=self.form)
        self.assertIn('还有未结委托',blocked.text)
        self.assertNotIn('name="token"',blocked.text)
        close = self.path + '/close/' + str(quest)
        conflict = self.admin.post(close,data={'reason':'无法继续','state':'taken/123'})
        self.assertEqual(conflict.status_code,409)
        self.assertIn('data-promotion-input', conflict.text)
        self.assertNotIn('name="token"', conflict.text)
        self.assertEqual(self.admin.post(close,data={'reason':'无法继续','state':'submitted/123'}).status_code,303)
        token = self.preview()
        purchase = self.external.post('/association/api/rewards/redeem',json={'id':self.item,'price':15,'request':'while-previewing'})
        self.assertEqual(purchase.status_code,200)
        self.assertEqual(self.confirm(token).status_code,409)
        self.assertEqual(self.confirm(self.preview(username=self.owner+'_new')).status_code,200)
        self.external.post('/login',json=dict(username=self.owner+'_new',password=self.password))
        archive = self.external.get('/account/tavern')
        self.assertIn('无法继续',archive.text)
        self.assertIn('交付说明',archive.text)
        link = re.search(r'href="(/account/tavern/attachments/closed/\d+)"',archive.text)[1]
        self.assertEqual(self.external.get(link).data,b'\x01\x02')
        self.assertEqual(self.admin.get(link).status_code,404)

    def test_racing_admins_share_one_credit(self):
        other = self.app.test_client()
        other.post('/login',json=dict(username='admin',password='ci-test-password-only'))
        tokens = [self.preview(),self.preview()]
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
        token = self.preview(username=self.owner+'_new')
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
        self.assertEqual(self.confirm(self.preview(), manager).status_code, 403)
        self.assertEqual(manager.post(f"/api/member/{created['id']}/role", json={'role':'reserve'}).status_code, 403)
        self.assertEqual(self.external.get('/association/api/me').status_code, 200)

    def test_guarded_candidates_and_manual_verification(self):
        self.assertEqual(self.admin.post(self.path,data=self.form|dict(evidence='wrong')).status_code,409)
        self.assertEqual(self.admin.post(self.path,data=self.form|dict(username='admin')).status_code,409)
        self.assertEqual(self.admin.post(self.path,data=self.form|dict(group_ids=999999)).status_code,409)
        token = self.preview(method='manual',evidence='当面核对招新名册和学号')
        self.assertEqual(self.admin.post(self.path+'/confirm',data={'token':token,'password':self.password}).status_code,400)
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
        wrong_code = self.admin.post(f'/guild/promotions/{other_file}', data=self.form)
        self.assertEqual(wrong_code.status_code, 409)
        name = self.form['name']
        self.admin.post('/api/member', json=dict(username=second+'_internal', name=name))
        token = self.preview()
        self.assertEqual(self.confirm(token).status_code, 409)
        res = self.admin.post(self.path+'/confirm', data=dict(token=token, verified='yes',
                              distinct_people='yes', password=self.password))
        self.assertEqual(res.status_code, 200)
        other = self.app.test_client()
        other.post('/login', json=dict(username=second,password='other-original-password'))
        self.assertEqual(other.get('/association/api/profile').json['balance'], 0)
        with closing(self.guild()) as db:
            self.assertIsNone(db.execute('SELECT member_id FROM guild_promotions WHERE file_id=?', (other_file,)).fetchone())

    def test_preview_matches_external_and_proposed_names(self):
        real, proposed = self.owner + '实名', self.owner + '拟用名'
        with closing(self.guild()) as db, db:
            db.execute('UPDATE users SET real_name=? WHERE name=?', (real, self.owner))
        for suffix, name in [('a', real), ('b', proposed)]:
            self.assertTrue(self.admin.post('/api/member', json=dict(username=self.owner+suffix, name=name)).json['ok'])
        preview = self.admin.post(self.path, data=dict(self.form, name=proposed))
        self.assertIn('匹配酒馆实名', preview.text)
        self.assertIn('匹配拟用姓名', preview.text)
        self.assertIn(self.owner+'a', preview.text)
        self.assertIn(self.owner+'b', preview.text)
        self.assertEqual(self.confirm(self.preview(name=self.owner+'不同姓名')).status_code, 409)
        shared = self.admin.post(self.path, data=dict(self.form, name=real))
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
