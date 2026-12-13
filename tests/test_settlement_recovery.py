"""Payout evidence across historical name changes and redemption replays."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from modules.association import guild_identity, rewards, server


class SettlementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'guild.sqlite3'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        server._create_schema(self.db)
        self.db.execute('ALTER TABLE progress ADD COLUMN awarded_coins INTEGER CHECK(awarded_coins >= 0)')
        # All events, including reuse of a released login, happen in one second.
        clock = patch.object(server, 'time', SimpleNamespace(time=lambda: 100))
        clock.start()
        self.addCleanup(clock.stop)
        self.db.execute("INSERT INTO quests(id,name,detail,mark,coins) VALUES(1,'测试 · 交付','说明','控',2)")

    def approval(self, name, coins, *, logged_coins=None):
        server.record_quest_history(self.db, 1, 'approve', 7, '审核员', '',
                                    {'submitter': name}, {'coins': coins})
        server.record_audit(self.db, 'deliveries', 'approve', '#1 测试 · 交付 · ' + name, 7, '审核员',
                            {'coins': coins if logged_coins is None else logged_coins})

    def rename(self, old, new):
        server.record_audit(self.db, 'users', 'rename', f'{old} -> {new}', 7, '审核员',
                            {'old_name': old, 'new_name': new})

    def restart(self):
        self.db.commit()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            rewards.migrate_settled_coins(db)
        return dict(self.db.execute('SELECT name,awarded_coins FROM progress'))

    def test_backfill_follows_multiple_renames_and_separates_reused_login(self):
        self.db.execute('ALTER TABLE progress DROP COLUMN awarded_coins')
        self.approval('first', 80)
        self.rename('first', 'middle')
        self.rename('middle', 'last')
        server.record_audit(self.db, 'users', 'create', 'first', 7, '审核员')
        self.approval('first', 0)
        self.db.executemany("INSERT INTO progress(name,quest,status,updated) VALUES(?,1,'done',100)",
                            [('first',), ('last',), ('no_history',)])
        expected = {'first': 0, 'last': 80, 'no_history': 2}
        self.assertEqual(self.restart(), expected)
        self.db.execute('UPDATE quests SET coins=900')
        self.assertEqual(self.restart(), expected)

    def test_repairs_only_proven_old_backfills_and_keeps_pending_order(self):
        self.approval('first', 80)
        self.rename('first', 'last')
        self.approval('first', 0)
        # Before this fix the first same-second approval was also assigned to the reused name.
        self.db.execute("INSERT INTO progress(name,quest,status,updated,awarded_coins) VALUES"
                        "('last',1,'done',100,2),('first',1,'done',100,80)")
        self.db.execute('UPDATE quests SET coins=900')
        server.record_quest_history(self.db, 1, 'edit', 7, '审核员', '', {'coins': 80}, {'coins': 2})
        self.db.execute("INSERT INTO guild_promotions(file_id,member_id,owner,bonus) VALUES(10,9,'last',30)")
        self.db.execute("INSERT INTO redemptions(member,reward,cost,created,request,status)"
                        " VALUES('last',1,20,100,'original','pending')")
        for _ in range(2):
            self.assertEqual(self.restart(), {'last': 80, 'first': 0})
            self.assertEqual(self.db.execute('SELECT request,status,cost FROM redemptions').fetchall(),
                             [('original', 'pending', 20)])
        self.db.execute("INSERT INTO users(name,salt,hash) VALUES('last','',''),('first','','')")
        guild_identity.initialize_registry(self.db)
        file_id = guild_identity.file_id(self.db, 'last')
        self.db.execute("UPDATE guild_promotions SET file_id=? WHERE owner='last'", (file_id,))
        self.db.commit()
        server.initialize(self.root)
        self.assertEqual(rewards.balance(self.db, file_id), 90)

    def test_no_repair_of_ambiguous_deleted_unrelated_or_newer_rows(self):
        self.approval('old1', 80, logged_coins=50)
        self.approval('old2', 80)
        server.record_audit(self.db, 'users', 'hard_delete', 'old2', 7, '审核员')
        self.approval('old3', 80)
        self.approval('old4', 80)
        self.approval('old5', 80)
        self.approval('old5', 40)
        for i in range(1, 6):
            self.rename(f'old{i}', f'new{i}')
        self.db.execute("INSERT INTO progress(name,quest,status,updated,awarded_coins) VALUES"
                        "('new1',1,'done',100,2),('new2',1,'done',100,2),('new3',1,'done',100,17),"
                        "('new4',1,'done',101,2),('new5',1,'done',100,2)")
        self.assertEqual(self.restart(), {'new1': 2, 'new2': 2, 'new3': 17, 'new4': 2, 'new5': 2})

    def test_unpaired_same_second_approval_cannot_replace_fixed_or_legacy_payout(self):
        self.approval('former', 80)
        server.record_quest_history(self.db, 1, 'approve', 7, '审核员', '',
                                    {'submitter': 'former'}, {'coins': 2})
        self.rename('former', 'now')
        self.db.execute("INSERT INTO progress(name,quest,status,updated,awarded_coins) VALUES('now',1,'done',100,2)")
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    self.db.execute('ALTER TABLE progress DROP COLUMN awarded_coins')
                for _ in range(2):
                    self.assertEqual(self.restart(), {'now': 2})

    def test_later_price_changes_cannot_create_new_repair_evidence(self):
        self.approval('former', 80)
        self.rename('former', 'now')
        self.db.execute("INSERT INTO progress(name,quest,status,updated,awarded_coins) VALUES('now',1,'done',100,17)")
        self.assertEqual(self.restart(), {'now': 17})
        self.db.execute('UPDATE quests SET coins=17')
        server.record_quest_history(self.db, 1, 'edit', 7, '审核员', '', {'coins': 2}, {'coins': 17})
        self.assertEqual(self.restart(), {'now': 17})
        with patch.object(rewards, '_reassigned_approvals') as replay:
            self.assertEqual(self.restart(), {'now': 17})
            replay.assert_not_called()

    def test_repair_and_completion_marker_rollback_together(self):
        self.approval('former', 80)
        self.rename('former', 'now')
        self.db.execute("INSERT INTO progress(name,quest,status,updated,awarded_coins) VALUES('now',1,'done',100,2)")
        self.db.execute("CREATE TABLE guild_migrations(name TEXT PRIMARY KEY) WITHOUT ROWID")
        self.db.execute("""CREATE TRIGGER reject_marker BEFORE INSERT ON guild_migrations
                           BEGIN SELECT RAISE(ABORT, 'marker failed'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'marker failed'):
            self.restart()
        self.assertEqual(self.db.execute('SELECT awarded_coins FROM progress').fetchone(), (2,))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM guild_migrations').fetchone(), (0,))
        self.db.execute('DROP TRIGGER reject_marker')
        self.assertEqual(self.restart(), {'now': 80})
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM guild_migrations').fetchone(), (1,))

    def test_old_name_does_not_pass_its_reward_to_an_unrelated_member_without_evidence(self):
        self.db.execute('ALTER TABLE progress DROP COLUMN awarded_coins')
        self.approval('reused', 80)
        self.rename('reused', 'renamed')
        self.approval('deleted', 60)
        server.record_audit(self.db, 'users', 'hard_delete', 'deleted', 7, '审核员')
        self.approval('ambiguous', 15)
        self.approval('ambiguous', 20)
        self.db.executemany("INSERT INTO progress(name,quest,status,updated) VALUES(?,1,'done',100)",
                            [('reused',), ('renamed',), ('deleted',), ('ambiguous',)])
        self.assertEqual(self.restart(), {'reused': 2, 'renamed': 80, 'deleted': 2, 'ambiguous': 2})

    def test_redemption_receipt_includes_committed_balance_and_current_replay_status(self):
        self.db.commit()
        server.initialize(self.root)
        self.db.row_factory = sqlite3.Row
        self.db.execute("INSERT INTO users(name,salt,hash) VALUES('owner','','')")
        file_id = guild_identity.file_id(self.db, 'owner')
        self.db.execute("INSERT INTO progress(file_id,quest,status,updated,awarded_coins) VALUES(?,1,'done',100,20)", (file_id,))
        self.db.execute("INSERT INTO rewards(title,price,mime,photo,stock) VALUES('徽章',6,'image/png',X'01',3)")

        def redeem():
            return rewards.dispatch(self.db, '/api/rewards/redeem', {'id': 1, 'price': 6, 'request': 'same-order'},
                                    file_id, 'member', server.field, server.read_image, server.Problem, review_required=True)

        receipt = redeem()
        self.assertEqual(receipt, {'id': 1, 'status': 'pending', 'balance': 14})
        self.assertEqual(redeem(), receipt)
        self.assertEqual(self.db.execute('SELECT stock FROM rewards').fetchone()[0], 2)
        self.db.execute("UPDATE redemptions SET status='cancelled'")
        self.assertEqual(redeem(), {'id': 1, 'status': 'cancelled', 'balance': 20})
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM redemptions').fetchone()[0], 1)
