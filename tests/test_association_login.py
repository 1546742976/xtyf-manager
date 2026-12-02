"""Verify shared web login, separate privileges, and immediate revocation."""
import sqlite3
import unittest
from contextlib import closing
from uuid import uuid4

from test_tasks import app_module


class AssociationLoginTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.name = 'guild_' + uuid4().hex[:12]
        self.local_password = 'local-test-password'
        with closing(sqlite3.connect(app_module.app.config['ASSOCIATION_DB'])) as db, db:
            app_module.association.server.new_user(db, self.name, self.local_password, 'member')

    def test_local_member_uses_guild_only(self):
        credentials = dict(username=self.name, password=self.local_password)
        self.assertEqual(self.client.post('/api/client/login', json=credentials).status_code, 400)
        self.assertEqual(self.client.post('/login', json=credentials).json['redirect'], '/association/')
        self.assertEqual(self.client.get('/association/api/me').json, dict(name=self.name, role='member'))
        self.assertEqual(self.client.get('/association/api/admin').status_code, 403)
        self.assertEqual(self.client.get('/api/data').status_code, 401)
        self.client.post('/logout')
        self.assertEqual(self.client.get('/association/api/me').status_code, 401)

    def test_manager_wins_collision_and_disable_revokes_access(self):
        admin = app_module.app.test_client()
        admin.post('/login', json=dict(username='admin', password='ci-test-password-only'))
        password = 'manager-test-password'
        member = admin.post('/api/member', json=dict(name=self.name, username=self.name, password=password))
        mid = member.json['id']
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=self.local_password)).status_code, 400)
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=password)).status_code, 200)
        who = self.client.get('/association/api/me').json
        self.assertNotEqual(who['name'], self.name)
        self.assertEqual(who['role'], 'admin')
        self.assertEqual(self.client.get('/association/api/admin').status_code, 200)
        self.assertTrue(admin.post(f'/api/member/{mid}/toggle', json={}).json['ok'])
        self.assertEqual(self.client.get('/association/api/me').status_code, 401)
        self.assertEqual(self.client.post('/login', json=dict(username=self.name, password=self.local_password)).status_code, 400)
