"""Reserve members can collaborate without gaining access to the other workspaces."""
import unittest
from uuid import uuid4

from test_tasks import app_module


class ReserveAccessTest(unittest.TestCase):
    def test_role_assignment_navigation_and_server_permissions(self):
        admin = app_module.app.test_client()
        admin.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})
        name = 'reserve_' + uuid4().hex[:10]
        credentials = {'username': name, 'password': 'reserve-test-password'}
        created = admin.post('/api/member', json=dict(credentials, name=name, role='reserve'))
        self.assertTrue(created.json['ok'])
        member = app_module.app.test_client()
        login = member.post('/login', json=credentials)
        self.assertTrue(login.json['must_change_password'])
        self.assertEqual(member.post('/login', json=credentials).json['redirect'], '/tasks')
        self.assertTrue(admin.post(f"/api/member/{created.json['id']}/role", json={'role': 'reserve', 'role_revision': 0}).json['ok'])
        self.assertEqual(member.get('/').location, '/tasks')
        for url in ('/tasks', '/tasks?type=daily', '/api/data', '/discussions', '/discussions/api/topics', '/account'):
            self.assertEqual(member.get(url).status_code, 200, url)
        account = member.get('/account').text
        self.assertNotIn('data-account-push', account)
        self.assertIn('id="pwa-install"', account)
        self.assertIn('立即更新', account)
        self.assertIn('data-account-push', admin.get('/account').text)
        self.assertEqual(member.get('/association/api/push').status_code, 403)
        html = member.get('/tasks').text.split('aria-label="业务工作区"', 1)[1].split('</nav>', 1)[0]
        self.assertIn('任务中心', html)
        self.assertIn('协作', html)
        for label in ('资产管理', '冒险家协会', '资金台账', '成员管理', '发票', '工作台'):
            self.assertNotIn(label, html)
        for url in ('/assets', '/funds/', '/invoices/', '/guild', '/association/', '/manage', '/members',
                    '/api/members', '/api/guild-hub/overview', '/api/admin/permissions'):
            self.assertEqual(member.get(url).status_code, 403, url)
        self.assertEqual(member.post('/api/member', json=credentials).status_code, 403)
        self.assertFalse(member.get('/api/client/bootstrap').json['permissions']['access_funds'])
        self.assertTrue(admin.post(f"/api/member/{created.json['id']}/role", json={'role': 'member', 'role_revision': 0}).json['ok'])
        self.assertEqual(member.get('/api/data').status_code, 401)
        self.assertTrue(admin.post(f"/api/member/{created.json['id']}/role", json={'role': 'reserve', 'role_revision': 1}).json['ok'])
