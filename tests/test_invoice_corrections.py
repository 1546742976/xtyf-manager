"""Corrections use the designated ID and never rewrite an allocated invoice."""
import io
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_tasks import app_module, set_permissions
from modules import invoices, security


class TestCorrectionBinding(unittest.TestCase):
    def test_only_the_original_chen_id_is_bound_even_after_rename_and_migration_retry(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE members(id INTEGER PRIMARY KEY, name TEXT, username TEXT, role TEXT, '
                   'is_active INTEGER, deleted_at TEXT, session_version INTEGER DEFAULT 1)')
        db.execute("INSERT INTO members VALUES(5,'陈虹宇','chy','manager',1,NULL,1)")
        db.execute("INSERT INTO members VALUES(6,'陈虹宇','same','admin',1,NULL,1)")
        security.migrate_security(db)
        db.execute("UPDATE members SET name='更名',username='changed' WHERE id=5")
        db.execute("UPDATE funds_personal_reviewer SET member_id=6")
        security.migrate_security(db)
        with patch.object(security, 'get_db', return_value=db), patch.dict(os.environ):
            os.environ.pop('INVOICE_CORRECTOR_MEMBER_ID', None)
            user = dict(id=5, role='manager', session_version=1)
            self.assertTrue(security.can_correct_invoices(user))
            self.assertFalse(security.can_correct_invoices(dict(user, id=6, role='admin')))
            self.assertFalse(security.can_correct_invoices(dict(user, session_version=2)))
            for flag in ('is_active=0', 'must_change_password=1', "deleted_at='2026-12-15'"):
                db.execute('SAVEPOINT disabled')
                db.execute(f'UPDATE members SET {flag} WHERE id=5')
                self.assertFalse(security.can_correct_invoices(user))
                db.execute('ROLLBACK TO disabled')


class InvoiceCorrectionCase(unittest.TestCase):
    def setUp(self):
        self.admin = self.login('admin', 'ci-test-password-only')
        self.chen, self.chen_id = self.member('陈虹宇', 'manager')
        self.assertEqual(set_permissions(self.admin, self.chen_id, ['invoices.manage']).status_code, 200)
        self.enterContext(patch.dict(os.environ, {'INVOICE_CORRECTOR_MEMBER_ID': str(self.chen_id)}))
        self.owner, self.owner_id = self.member('测试成员')

    def login(self, username, password):
        client = app_module.app.test_client()
        self.assertTrue(client.post('/login', json=dict(username=username, password=password)).get_json()['ok'])
        return client

    def member(self, name, role='member'):
        account = dict(name=name, username='bill_' + uuid4().hex[:12], password='invoice-test-only', role=role)
        body = self.admin.post('/api/member', json=account).get_json()
        self.assertTrue(body['ok'], body)
        return self.login(account['username'], account['password']), body['id']

    def issue(self, amount='46.50', status='未报销', pdf=None, number=None):
        pdf = pdf or b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF'
        upload = self.chen.post('/invoices/api/upload', data={'file': (io.BytesIO(pdf), 'invoice.pdf')}).get_json()
        response = self.chen.post('/invoices/api/upload/confirm', json={
            'tmp_path': upload['tmp_path'], 'month': '2026.12', 'date': '2026-12-06', 'status': status,
            'amount': amount, 'submitter_id': self.owner_id, 'invoice_number': number or uuid4().hex[:16],
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()['rel_path']

    def row(self, invoice, client=None):
        result = (client or self.chen).get('/invoices/api/invoices', query_string={'id': invoice}).get_json()
        return result['data'][0] if result['data'] else None

    def ref(self, invoice):
        return {'id': invoice, 'revision': self.row(invoice)['revision']}

    def allocate(self, invoice):
        response = self.owner.post('/funds/api/records', json={
            'request_id': uuid4().hex, 'record_type': '出', 'self_funded': True, 'amount': '46.50',
            'source_dest': '合成发票', 'record_date': '2026-12-06', 'invoice_ids': [invoice],
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        return '/funds/api/records/' + str(response.get_json()['id'])


class TestInvoiceCorrections(InvoiceCorrectionCase):
    def test_only_bound_finance_id_can_correct(self):
        same, other = self.member('陈虹宇', 'manager')
        self.assertEqual(set_permissions(self.admin, other, ['invoices.manage', 'funds.review']).status_code, 200)
        invoice = self.issue()
        with patch.dict(os.environ, {'FUNDS_PERSONAL_REVIEWER_ID': str(other)}):
            for client in (self.admin, same, self.owner, self.chen):
                allowed = client is self.chen
                bootstrap = client.get('/api/client/bootstrap').get_json()
                self.assertEqual(bootstrap['can_correct_invoices'], allowed)
                self.assertEqual(bootstrap['permissions']['correct_invoices'], allowed)
                response = client.post('/invoices/api/invoice/correct-amount',
                                       json={**self.ref(invoice), 'amount': '55.10'})
                self.assertEqual(response.status_code, 200 if allowed else 403, response.get_json())
        self.assertEqual(set_permissions(self.admin, self.chen_id, []).status_code, 200)
        self.assertFalse(self.chen.get('/api/client/bootstrap').get_json()['can_correct_invoices'])
        self.assertEqual(self.chen.post('/invoices/api/invoice/correct-amount', json={}).status_code, 403)

    def test_amount_is_canonical_after_refresh_export_and_move(self):
        invoice = self.issue(status='已报销')
        original = Path(invoices.BASE_DIR, invoice).read_bytes()
        ref = self.ref(invoice)
        for bad in ('', 0, '-1', '0.004', 'NaN', True, [], None, '1e60'):
            result = self.chen.post('/invoices/api/invoice/correct-amount', json={**ref, 'amount': bad})
            self.assertEqual(result.status_code, 400, result.get_json())
        before = int(self.owner.get('/invoices/api/stats').get_json()['total_amount_cents'])
        corrected = self.chen.post('/invoices/api/invoice/correct-amount', json={**ref, 'amount': '500.005'})
        self.assertEqual(corrected.status_code, 200, corrected.get_json())
        # Even when INVOICES_DIR uses a Windows short name the original
        # relative ID must be used in the receipt, detail and revision check.
        self.assertEqual(corrected.get_json()['id'], invoice)
        self.assertEqual(self.row(invoice, self.owner)['amount_cents'], '50001')
        self.assertEqual(corrected.get_json()['amount'], '500.01')
        self.assertEqual(self.chen.post('/invoices/api/invoice/correct-amount',
                         json={**ref, 'amount': '10'}).status_code, 409)
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        row = self.row(invoice, self.owner)
        self.assertEqual((row['amount_cents'], row['source'], row['status']), ('50001', '人工修正', '已报销'))
        self.assertNotIn('history', row)
        after = int(self.owner.get('/invoices/api/stats').get_json()['total_amount_cents'])
        self.assertEqual(after - before, 50001 - 4650)
        self.assertNotIn(invoice, [r['id'] for r in self.owner.get('/funds/api/application-invoices').get_json()['data']])
        csv = self.admin.get('/invoices/api/export/download').get_data(as_text=True)
        self.assertIn('500.01,人工修正', csv)
        moved = self.admin.post('/invoices/api/invoice/update', json={'id': invoice, 'month': '2026.11'}).get_json()
        self.assertEqual(Path(invoices.BASE_DIR, moved['id']).read_bytes(), original)
        row = self.row(moved['id'])
        self.assertEqual(row['amount_cents'], '50001')
        change, = row['history']
        self.assertEqual((change['before'], change['after'], change['actor_id']), ('46.50', '500.01', self.chen_id))
        self.assertTrue(change['at'])

    def test_change_submitter_single_and_batch_is_audited_and_private(self):
        first, second = self.issue(), self.issue()
        new_user, new_id = self.member('测试成员')
        old_ref = self.ref(first)
        response = self.admin.post('/invoices/api/invoice/update', json={**old_ref, 'submitter_id': new_id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.chen.post('/invoices/api/invoice/update',
                         json={**old_ref, 'submitter_id': self.owner_id}).status_code, 409)
        self.assertIsNone(self.row(first, self.owner))
        self.assertEqual(self.owner.get('/invoices/file/' + first).status_code, 403)
        self.assertEqual(self.row(first, new_user)['submitter_id'], new_id)
        response = self.chen.post('/invoices/api/invoice/batch', json={
            'ids': [first, second], 'updates': {'submitter_id': new_id}})
        self.assertEqual(response.status_code, 200)
        for invoice in (first, second):
            event, = self.row(invoice)['history']
            self.assertEqual((event['action'], event['before'], event['after']), ('submitter', self.owner_id, new_id))
            self.assertEqual(self.row(invoice, new_user)['submitter_id'], new_id)
            self.assertIsNone(self.row(invoice, self.owner))

    def test_allocated_invoice_rejects_each_write_before_any_batch_change(self):
        invoice, free = self.issue(), self.issue()
        path = self.allocate(invoice)
        self.assertTrue(self.row(invoice)['allocated'])
        ref = self.ref(invoice)
        before = invoices.load_meta()
        for url, payload in (
            ('correct-amount', {**ref, 'amount': '1'}),
            ('update', {'id': invoice, 'submitter_id': 0}),
            ('batch', {'ids': [free, invoice], 'updates': {'submitter_id': self.chen_id}}),
        ):
            self.assertEqual(self.chen.post('/invoices/api/invoice/' + url, json=payload).status_code, 409)
        self.assertEqual(invoices.load_meta(), before)
        self.assertEqual(self.owner.put(path + '/application-invoices',
                         json={'version': 1, 'invoice_ids': []}).status_code, 200)
        self.assertFalse(self.row(invoice)['allocated'])
        self.assertEqual(self.chen.post('/invoices/api/invoice/correct-amount',
                         json={**self.ref(invoice), 'amount': '26.50'}).status_code, 200)
        choices = self.owner.get('/funds/api/application-invoices').get_json()['data']
        self.assertEqual(next(item['amount_cents'] for item in choices if item['id'] == invoice), '2650')

    def test_batch_checks_allocated_invoice_even_when_it_already_has_target_owner(self):
        locked, free = self.issue(), self.issue()
        self.allocate(locked)
        self.assertEqual(self.admin.post('/invoices/api/invoice/update', json={
            **self.ref(free), 'submitter_id': self.chen_id}).status_code, 200)
        before = invoices.load_meta()
        response = self.chen.post('/invoices/api/invoice/batch', json={
            'ids': [free, locked], 'updates': {'submitter_id': self.owner_id}})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['code'], 'INVOICE_ALLOCATED')
        self.assertEqual(invoices.load_meta(), before)

    def test_batch_and_correction_roll_back_on_storage_failure(self):
        first, second = self.issue(), self.issue()
        refs = {key: self.ref(key)['revision'] for key in (first, second)}
        body = {'ids': [first, second], 'updates': {'status': '正在报销', 'submitter_id': self.chen_id},
                'revisions': refs}
        old = invoices.load_meta()
        rename = os.rename

        def fail_second(source, destination):
            if Path(source) == Path(invoices.BASE_DIR, second):
                raise OSError('synthetic failure')
            rename(source, destination)

        with patch.object(invoices.os, 'rename', side_effect=fail_second):
            self.assertEqual(self.chen.post('/invoices/api/invoice/batch', json=body).status_code, 503)
        with patch.object(invoices, 'save_meta', side_effect=OSError('synthetic failure')):
            self.assertEqual(self.admin.post('/invoices/api/invoice/batch', json=body).status_code, 503)
            self.assertEqual(self.chen.post('/invoices/api/invoice/correct-amount',
                             json={**self.ref(first), 'amount': '88'}).status_code, 503)
        self.assertEqual(invoices.load_meta(), old)
        for key in (first, second):
            self.assertTrue(Path(invoices.BASE_DIR, key).is_file())
        self.assertEqual(self.admin.post('/invoices/api/invoice/update',
                         json={'id': first, 'submitter_id': self.chen_id}).status_code, 200)
        self.assertEqual(self.chen.post('/invoices/api/invoice/batch', json=body).status_code, 409)
        self.assertEqual(invoices.load_meta()[second], old[second])
