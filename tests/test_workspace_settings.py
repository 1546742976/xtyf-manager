"""Eight palettes, account isolation and the shared Beijing-calendar target."""
from datetime import date, datetime, timezone
import json
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_tasks import app_module
from modules import workspace_settings as settings


class TestWorkspaceSettings(unittest.TestCase):
    def setUp(self):
        self.admin = app_module.app.test_client()
        self.admin.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})
        self.name = 'settings_' + uuid4().hex[:12]
        self.password = 'settings-member-password'
        result = self.admin.post('/api/member', json={
            'name': '外观设置测试', 'username': self.name, 'password': self.password})
        self.assertEqual(result.status_code, 200)
        self.member = self.member_login()
        self.member_id = self.member.get('/api/account/profile').get_json()['profile']['id']
        self.before_countdown = self.admin.get('/api/workspace/countdown').get_json()['countdown']
        self.before_preferences = self.admin.get('/api/account/preferences').get_json()

    def tearDown(self):
        current = self.admin.get('/api/workspace/countdown').get_json()['countdown']
        if (current['title'], current['target_date']) != (
                self.before_countdown['title'], self.before_countdown['target_date']):
            self.admin.put('/api/workspace/countdown', json={
                'title': self.before_countdown['title'],
                'target_date': self.before_countdown['target_date'], 'version': current['version']})
        self.admin.post('/api/account/preferences', json={
            key: self.before_preferences[key] for key in (
                'mode', 'light_theme', 'dark_theme', 'light_custom', 'dark_custom',
                'light_accent', 'dark_accent')})

    def member_login(self):
        client = app_module.app.test_client()
        self.assertEqual(client.post('/login', json={
            'username': self.name, 'password': self.password}).status_code, 200)
        return client

    def test_all_palettes_persist_across_sessions_without_revoking_login(self):
        other_device = self.member_login()
        session_version = self.member.get('/api/data').get_json()['me']['session_version']
        for light in sorted(settings.LIGHT_THEMES):
            for dark in sorted(settings.DARK_THEMES):
                body = {'mode': 'system', 'light_theme': light, 'dark_theme': dark}
                response = self.member.post('/api/account/preferences', json=body)
                self.assertEqual(response.status_code, 200)
                saved = other_device.get('/api/account/preferences').get_json()
                self.assertEqual({key: saved[key] for key in body}, body)
                self.assertEqual(saved['theme'], 'light')
        self.assertEqual(self.member_login().get('/api/account/preferences').get_json()['mode'], 'system')
        self.assertEqual(other_device.get('/api/data').get_json()['me']['session_version'], session_version)
        self.assertEqual(self.admin.get('/api/account/preferences').get_json(), self.before_preferences)

    def test_layout_is_independent_of_palettes_and_scoped_to_active_member(self):
        route = '/api/account/preferences'
        device = self.member_login()
        version = device.get('/api/data').json['me']['session_version']
        colors = {'mode': 'system', 'light_theme': 'paw', 'dark_theme': 'xueli',
                  'light_custom': True, 'dark_custom': True,
                  'light_accent': '#112233', 'dark_accent': '#aabbcc'}
        self.assertEqual(self.member.post(route, json=colors).status_code, 200)
        before = device.get(route).json
        self.assertEqual(before['workspace_layout'], 'classic')
        self.assertEqual(self.member.post(route, json={'workspace_layout': 'clarity'}).json,
                         {'ok': True, 'workspace_layout': 'clarity'})
        self.assertEqual(device.get(route).json, dict(before, workspace_layout='clarity'))
        self.assertEqual(device.get('/api/data').json['me']['session_version'], version)
        self.assertEqual(self.admin.get(route).json, self.before_preferences)
        for url in ('/', '/tasks', '/tasks?type=daily', '/account', '/funds/', '/invoices/', '/discussions/'):
            with self.subTest(url=url):
                page = device.get(url)
                self.assertEqual(page.status_code, 200)
                html = page.get_data(as_text=True)
                self.assertIn('data-workspace-layout="clarity"', html)
                self.assertIn('clarity/workspace.css', html)
                self.assertEqual(html.count('id="workspace-sidebar"'), 1)
                self.assertNotIn('id="ws-team"', html)
                self.assertNotIn('href="/members"', html)
                self.assertNotIn('id="quick-links-edit"', html)
        # An older device switching colors should leave the new preference intact.
        self.assertEqual(device.post(route, json={'theme': 'dark'}).status_code, 200)
        self.assertEqual(self.member_login().get(route).json['workspace_layout'], 'clarity')
        self.assertEqual(device.post(route, json={'workspace_layout': 'classic'}).status_code, 200)
        restored = self.member.get(route).json
        self.assertEqual(restored, dict(before, theme='dark', mode='dark'))
        html = self.member.get('/').get_data(as_text=True)
        self.assertIn('data-workspace-layout="classic"', html)
        self.assertNotIn('clarity/', html)

    def test_layout_rejects_invalid_or_cross_account_writes(self):
        route = '/api/account/preferences'
        before = self.member.get(route).json
        valid = {'workspace_layout': 'clarity'}
        for body in ([{'workspace_layout': value} for value in ('', 'other', True, 1, [], {}, None)]
                     + [dict(valid, member_id=1), dict(valid, theme='dark'), dict(valid, role='admin')]):
            with self.subTest(body=body):
                self.assertEqual(self.member.post(route, json=body).status_code, 400)
        self.assertEqual(self.member.post(route, json=valid, headers={'X-CSRF-Token': 'invalid'}).status_code, 403)
        anonymous = app_module.app.test_client()
        self.assertEqual(anonymous.post(route, json=valid).status_code, 401)
        self.assertEqual(self.member.get(route).json, before)
        self.assertEqual(self.admin.get(route).json, self.before_preferences)

    def test_reserve_layout_does_not_grant_navigation_or_business_permissions(self):
        changed = self.admin.post(f'/api/member/{self.member_id}/profile',
                                  json={'role': 'reserve', 'role_revision': 0})
        self.assertEqual(changed.status_code, 200)
        reserve = self.member_login()
        saved = reserve.post('/api/account/preferences', json={'workspace_layout': 'clarity'})
        self.assertEqual(saved.status_code, 200)
        html = reserve.get('/tasks').get_data(as_text=True)
        self.assertIn('data-workspace-layout="clarity"', html)
        self.assertIn('href="/account"', html)
        self.assertIn('href="/discussions"', html)
        for restricted in ('ws-finance', 'ws-team', 'href="/members"', 'href="/funds/"', 'href="/guild"'):
            self.assertNotIn(restricted, html)
        self.assertEqual(reserve.get('/api/members').status_code, 403)

    def test_layout_migration_defaults_and_repeated_startup(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE members(id INTEGER PRIMARY KEY, ui_theme TEXT);
            INSERT INTO members VALUES (1,'dark');
        """)
        settings.migrate(db)
        row = db.execute('SELECT workspace_layout,theme_mode FROM members').fetchone()
        self.assertEqual(row, ('classic', 'dark'))
        with db:
            db.execute("UPDATE members SET workspace_layout='clarity',dark_theme='graphite'")
        settings.migrate(db)
        row = db.execute('SELECT workspace_layout,theme_mode,dark_theme FROM members').fetchone()
        self.assertEqual(row, ('clarity', 'dark', 'graphite'))
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE members SET workspace_layout='unknown'")

    def test_legacy_switch_preserves_palettes_and_exits_system(self):
        self.member.post('/api/account/preferences', json={
            'mode': 'system', 'light_theme': 'paw', 'dark_theme': 'xueli'})
        response = self.member.post('/api/account/preferences', json={'theme': 'dark'})
        self.assertEqual({key: response.get_json()[key] for key in (
            'ok', 'mode', 'theme', 'light_theme', 'dark_theme')}, {
            'ok': True, 'mode': 'dark', 'theme': 'dark', 'light_theme': 'paw', 'dark_theme': 'xueli'})
        self.member.post('/api/account/preferences', json={
            'mode': 'system', 'light_theme': 'silver', 'dark_theme': 'graphite'})
        self.assertEqual(self.member.get('/api/account/preferences').get_json()['theme'], 'dark')

    def test_invalid_preference_requests_are_atomic_and_cannot_target_others(self):
        valid = {'mode': 'dark', 'light_theme': 'paw', 'dark_theme': 'xueli'}
        previous = self.member.get('/api/account/preferences').get_json()
        invalid = [dict(valid, member_id=1), dict(valid, role='admin'), dict(valid, theme='dark'),
                   dict(valid, mode='automatic'), dict(valid, light_theme='space'),
                   dict(valid, dark_theme='paw'), dict(valid, mode=True),
                   dict(valid, light_theme=[]), {'mode': 'dark'}, {'theme': 'xueli'}]
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(self.member.post('/api/account/preferences', json=body).status_code, 400)
                self.assertEqual(self.member.get('/api/account/preferences').get_json(), previous)
        self.assertEqual(self.member.post('/api/account/preferences', json=valid,
                                         headers={'X-CSRF-Token': 'invalid'}).status_code, 403)
        self.assertEqual(self.member.get('/api/account/preferences').get_json(), previous)
        anonymous = app_module.app.test_client()
        self.assertEqual(anonymous.post('/api/account/preferences', json=valid).status_code, 401)

    def test_custom_palettes_persist_validate_and_migrate_without_overwriting(self):
        custom = {'mode': 'system', 'light_theme': 'silver', 'dark_theme': 'space',
                  'light_custom': True, 'dark_custom': True,
                  'light_accent': '#A1b2C3', 'dark_accent': '#123abc'}
        session_version = self.member.get('/api/data').get_json()['me']['session_version']
        response = self.member.post('/api/account/preferences', json=custom)
        self.assertEqual(response.status_code, 200)
        expected = dict(custom, light_accent='#a1b2c3')
        saved = self.member_login().get('/api/account/preferences').get_json()
        self.assertEqual({key: saved[key] for key in custom}, expected)
        self.assertEqual(self.member.get('/api/data').get_json()['me']['session_version'], session_version)
        self.assertIn('data-palette="custom-light"', self.member.get('/tasks').get_data(as_text=True))
        from modules.workspace_settings import migrate as migrate_appearance
        with app_module.app.app_context():
            migrate_appearance(settings.get_db())
        self.assertEqual({key: self.member.get('/api/account/preferences').get_json()[key]
                          for key in custom}, expected)
        for invalid_fields in ({'light_accent': '#fff'}, {'dark_accent': '#11223344'},
                      {'light_custom': 1}, {'dark_custom': 'true'},
                      {'light_accent': 'red'}, {'dark_accent': '#00zz00'}):
            invalid = dict(custom, **invalid_fields)
            self.assertEqual(self.member.post('/api/account/preferences', json=invalid).status_code, 400)
            self.assertEqual({key: self.member.get('/api/account/preferences').get_json()[key]
                              for key in custom}, expected)
        self.assertEqual(self.member.post('/api/account/preferences', json={
            'mode': 'light', 'light_theme': 'mist', 'dark_theme': 'graphite'}).status_code, 200)
        self.assertFalse(self.member.get('/api/account/preferences').get_json()['light_custom'])
        self.assertFalse(self.member.get('/api/account/preferences').get_json()['dark_custom'])

    def test_countdown_read_permissions_and_admin_only_write_with_audit(self):
        initial = self.member.get('/api/workspace/countdown').get_json()['countdown']
        self.assertNotIn('id="countdown-config"', self.member.get('/').get_data(as_text=True))
        self.assertIn('id="countdown-config"', self.admin.get('/').get_data(as_text=True))
        body = {'title': '完整形态考核', 'target_date': '2026-12-12', 'version': initial['version']}
        self.assertEqual(self.member.put('/api/workspace/countdown', json=body).status_code, 403)
        self.admin.post(f'/api/member/{self.member_id}/profile', json={'role': 'manager', 'role_revision': 0})
        manager = self.member_login()
        self.assertEqual(manager.put('/api/workspace/countdown', json=body).status_code, 403)
        self.assertEqual(manager.get('/api/workspace/countdown').status_code, 200)
        self.assertEqual(self.admin.put('/api/workspace/countdown', json=body,
                                       headers={'X-CSRF-Token': 'invalid'}).status_code, 403)
        saved = self.admin.put('/api/workspace/countdown', json=body)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()['countdown']['title'], body['title'])
        self.assertTrue(saved.get_json()['countdown']['configured'])
        with sqlite3.connect(app_module.DB_PATH) as db:
            action, outcome, details = db.execute(
                "SELECT action,outcome,details FROM security_audit WHERE target=? ORDER BY id DESC LIMIT 1",
                ('/api/workspace/countdown',)).fetchone()
        self.assertEqual(action, 'workspace_settings.workspace_countdown')
        self.assertEqual(outcome, 'success')
        self.assertEqual(json.loads(details)['countdown']['target_date'], body['target_date'])
        anonymous = app_module.app.test_client()
        self.assertEqual(anonymous.get('/api/workspace/countdown').status_code, 401)
        self.assertEqual(anonymous.put('/api/workspace/countdown', json=body).status_code, 401)

    def test_countdown_versions_and_clear(self):
        version = self.before_countdown['version']
        first = {'title': '目标 A', 'target_date': '2026-12-01', 'version': version}
        saved = self.admin.put('/api/workspace/countdown', json=first).get_json()['countdown']
        conflict = self.admin.put('/api/workspace/countdown', json=dict(first, title='目标 B'))
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.get_json()['countdown']['title'], '目标 A')
        self.assertEqual(saved['version'], version + 1)
        cleared = self.admin.put('/api/workspace/countdown', json={
            'title': '', 'target_date': '', 'version': saved['version']}).get_json()['countdown']
        self.assertFalse(cleared['configured'])
        self.assertIsNone(cleared['days_left'])
        self.assertEqual(cleared['version'], saved['version'] + 1)

    def test_countdown_invalid_configuration_does_not_modify_state(self):
        body = {'title': '考核', 'target_date': '2026-12-01', 'version': self.before_countdown['version']}
        invalid = [dict(body, title=''), dict(body, target_date=''), dict(body, title='a' * 81),
                   dict(body, title='hello\x00world'), dict(body, target_date='2026-02-30'),
                   dict(body, target_date='2026-1-1'), dict(body, target_date='2026-12-01T00:00:00'),
                   dict(body, target_date=None), dict(body, version=True), dict(body, version=1.5),
                   dict(body, version=0), dict(body, version=2**63), dict(body, enabled=True)]
        for candidate in invalid:
            with self.subTest(candidate=candidate):
                self.assertEqual(self.admin.put('/api/workspace/countdown', json=candidate).status_code, 400)
                self.assertEqual(self.admin.get('/api/workspace/countdown').get_json()['countdown'],
                                 self.before_countdown)

    def test_quick_links_save_checks_current_admin_inside_write_transaction(self):
        endpoint = '/api/workspace/quick-links'
        before = self.admin.get(endpoint).get_json()
        payload = {'markdown': '- [任务中心](/tasks)', 'version': before['version']}
        resolve = settings.current_user
        for changes in (None, {'role': 'manager'}, {'must_change_password': True}):
            with self.subTest(identity=changes):
                def current_identity():
                    actor = resolve()
                    if not settings.get_db().in_transaction:
                        return actor
                    return dict(actor, **changes) if changes is not None else None

                with patch.object(settings, 'current_user', side_effect=current_identity):
                    denied = self.admin.put(endpoint, json=payload)
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.get_json()['error'], '管理员身份已变化，请重新登录')
                self.assertEqual(self.admin.get(endpoint).get_json(), before)

        saved = self.admin.put(endpoint, json=dict(payload, markdown=before['markdown']))
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()['version'], before['version'] + 1)


class TestWorkspaceMigrationAndCalendar(unittest.TestCase):
    def test_invalid_layout_falls_back_on_read_and_migration(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute("CREATE TABLE members(id INTEGER PRIMARY KEY, ui_theme TEXT DEFAULT 'light', workspace_layout TEXT)")
        db.executemany("INSERT INTO members(workspace_layout) VALUES(?)", [(None,), ('unknown',), ('clarity',)])
        db.commit()
        with patch('common.session', {'uid': 1, 'session_version': 1}), patch('common.get_db') as get_db:
            for layout in (None, 'unknown'):
                get_db.return_value.execute.return_value.fetchone.return_value = {
                    'session_version': 1, 'avatar_key': None, 'workspace_layout': layout}
                self.assertEqual(settings.current_user()['workspace_layout'], 'classic')
        settings.migrate(db)
        self.assertEqual(db.execute("SELECT workspace_layout FROM members ORDER BY id").fetchall(),
                         [('classic',), ('classic',), ('clarity',)])

    def test_migration_preserves_legacy_dark_and_new_choices_on_repeat(self):
        db = sqlite3.connect(':memory:')
        db.execute("CREATE TABLE members(id INTEGER PRIMARY KEY,ui_theme TEXT NOT NULL DEFAULT 'light' "
                   "CHECK(ui_theme IN ('light','dark')))")
        db.executemany('INSERT INTO members(id,ui_theme) VALUES(?,?)', [(1, 'dark'), (2, 'light')])
        db.commit()
        settings.migrate(db)
        self.assertEqual(db.execute('SELECT ui_theme,theme_mode,light_theme,dark_theme FROM members WHERE id=1')
                         .fetchone(), ('dark', 'dark', 'silver', 'space'))
        db.execute("UPDATE members SET theme_mode='system',light_theme='paw',dark_theme='xueli' WHERE id=1")
        db.execute("UPDATE workspace_countdown SET title='目标',target_date='2028-02-29',version=7")
        db.commit()
        settings.migrate(db)
        self.assertEqual(db.execute('SELECT theme_mode,light_theme,dark_theme FROM members WHERE id=1')
                         .fetchone(), ('system', 'paw', 'xueli'))
        self.assertEqual(db.execute('SELECT title,target_date,version FROM workspace_countdown').fetchall(),
                         [('目标', '2028-02-29', 7)])
        db.execute('INSERT INTO members(id) VALUES(3)')
        self.assertEqual(db.execute('SELECT theme_mode,light_theme,dark_theme FROM members WHERE id=3').fetchone(),
                         ('light', 'silver', 'space'))
        db.close()

    def test_calendar_days_today_past_leap_and_shanghai_boundary(self):
        for target, today, expected in [('2026-10-16', date(2026, 10, 16), 0),
                                        ('2026-10-15', date(2026, 10, 16), -1),
                                        ('2026-10-19', date(2026, 10, 16), 3),
                                        ('2028-03-01', date(2028, 2, 28), 2)]:
            actual = settings.countdown_payload({'title': '考核', 'target_date': target, 'version': 1}, today)
            self.assertEqual(actual['days_left'], expected)
        utc_instant = datetime(2026, 10, 15, 16, 1, tzinfo=timezone.utc)
        with patch.object(settings, 'datetime') as clock:
            clock.now.side_effect = lambda tz: utc_instant.astimezone(tz)
            self.assertEqual(settings.beijing_today(), date(2026, 10, 16))


if __name__ == '__main__':
    unittest.main()
