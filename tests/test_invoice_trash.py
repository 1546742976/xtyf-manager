"""The recycle bin is recoverable, private and excluded from normal operations."""
from concurrent.futures import ThreadPoolExecutor
import io
import os
from pathlib import Path
import sqlite3
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4
import zipfile

from modules import invoice_storage
from test_invoice_corrections import InvoiceCorrectionCase
from modules import invoices


class TestInvoiceTrash(InvoiceCorrectionCase):
    def remove(self, key, reason='重复开具，核对原件后移除'):
        result = self.chen.post('/invoices/api/invoice/trash', json={**self.ref(key), 'reason': reason})
        self.assertEqual(result.status_code, 200, result.get_json())
        return result.get_json()['trash_id']

    def restore(self, token):
        return self.chen.post('/invoices/api/invoice/restore', json={'trash_id': token})

    def test_private_roundtrip_preserves_identity_amount_and_pdf(self):
        key = self.issue(status='正在报销')
        original = Path(invoices.BASE_DIR, key).read_bytes()
        before = invoices.load_meta()[key]
        self.assertEqual(self.chen.post('/invoices/api/invoice/correct-amount',
                         json={**self.ref(key), 'amount': '78.26'}).status_code, 200)
        reference = self.ref(key)
        self.admin.post('/invoices/api/export', json={})
        for client in (self.admin, self.owner):
            self.assertEqual(client.post('/invoices/api/invoice/trash',
                                        json={**reference, 'reason': '作废'}).status_code, 403)
            self.assertEqual(client.get('/invoices/api/trash').status_code, 403)
        token = self.remove(key)
        self.assertEqual(self.chen.post('/invoices/api/invoice/trash',
                         json={**reference, 'reason': '作废'}).status_code, 404)
        self.assertNotIn(key, invoices.load_meta())
        self.assertNotIn(key, invoices.load_cache())
        self.assertIsNone(self.row(key))
        self.assertEqual(self.owner.get('/invoices/api/stats').get_json()['total_count'], 0)
        self.assertEqual(self.owner.get('/funds/api/application-invoices').get_json()['data'], [])
        self.assertEqual(self.chen.get('/invoices/file/' + key).status_code, 404)
        trash = self.chen.get('/invoices/api/trash').get_json()['data']
        row = next(item for item in trash if item['trash_id'] == token)
        self.assertEqual((row['amount'], row['status'], row['submitter_id'], row['actor_id']),
                         ('78.26', '正在报销', self.owner_id, self.chen_id))
        self.assertIn('核对原件', row['reason'])
        self.assertNotIn('personal_invoice_key', row)
        private = f'.trash/{token}.pdf'
        for client in (self.chen, self.admin, self.owner):
            self.assertEqual(client.get('/invoices/file/' + private).status_code, 404)
            opened = client.get('/invoices/api/open_file', query_string={'rel_path': private})
            self.assertFalse(opened.get_json()['success'])
            self.assertEqual(client.get('/invoices/api/check-duplicate',
                             query_string={'rel_path': private}).status_code, 403)
        self.assertEqual(self.admin.post('/invoices/api/invoice/update',
                         json={'id': private, 'status': '已报销'}).status_code, 400)
        self.assertEqual(self.admin.post('/invoices/api/invoice/batch',
                         json={'ids': [private], 'updates': {'submitter_id': 1}}).status_code, 400)
        self.assertEqual(self.admin.post('/invoices/api/invoice/restore', json={'trash_id': token}).status_code, 403)
        self.assertNotIn(key, self.admin.get('/invoices/api/export/download').get_data(as_text=True))
        with self.admin.get('/invoices/api/export_zip') as response:
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertFalse(any('.trash' in name for name in archive.namelist()))
                for name in archive.namelist():
                    self.assertNotIn(key.encode(), archive.read(name))
                    self.assertNotIn(original, archive.read(name))
        self.assertFalse(invoices.check_duplicates(private))
        self.chen.post('/invoices/api/refresh')
        self.assertIsNone(self.row(key))
        restored = self.restore(token)
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.get_json()['id'], key)
        self.assertEqual(self.restore(token).status_code, 404)
        self.assertEqual(before['personal_invoice_key'], invoices.load_meta()[key]['personal_invoice_key'])
        self.assertEqual(self.row(key, self.owner)['amount'], '78.26')
        self.assertEqual(Path(invoices.BASE_DIR, key).read_bytes(), original)
        self.assertEqual([item['action'] for item in self.row(key)['history']], ['amount', 'trash', 'restore'])
        self.assertEqual(self.chen.post('/invoices/api/invoice/trash',
                         json={**reference, 'reason': '旧请求'}).status_code, 409)

    def test_invalid_reason_and_allocations_reject_even_after_payment(self):
        key = self.issue()
        reference = self.ref(key)
        for reason in ('  ', None, [], 'x' * 501):
            self.assertEqual(self.chen.post('/invoices/api/invoice/trash',
                             json={**reference, 'reason': reason}).status_code, 400)
        for token in ('', '../', 'A' * 32, 7):
            self.assertEqual(self.restore(token).status_code, 400)
        with patch('modules.funds.allocated_personal_invoice_keys', side_effect=sqlite3.OperationalError()):
            self.assertEqual(self.chen.post('/invoices/api/invoice/trash',
                             json={**reference, 'reason': '错票'}).status_code, 503)
        path = self.allocate(key)
        self.assertEqual(self.chen.post('/invoices/api/invoice/trash',
                         json={**reference, 'reason': '错票'}).status_code, 409)
        with patch.dict(os.environ, {'FUNDS_PERSONAL_REVIEWER_ID': '1'}):
            self.assertEqual(self.admin.post(path + '/review', json={'version': 1}).status_code, 200)
            choices = self.admin.get(path + '/personal-invoices').get_json()
            paid = self.admin.post(path + '/personal-reimbursement',
                                   json={'version': 2, 'generation': choices['generation'], 'invoice_ids': [key]})
            self.assertEqual(paid.status_code, 200, paid.get_json())
        for action, fields in (('trash', {'reason': '错票'}), ('correct-amount', {'amount': '35.26'}),
                               ('update', {'submitter_id': self.chen_id})):
            result = self.chen.post('/invoices/api/invoice/' + action, json={**reference, **fields})
            self.assertEqual(result.status_code, 409)
        self.assertEqual(self.row(key, self.owner)['amount'], '46.50')

    def test_collision_number_and_content_conflicts_do_not_overwrite_files(self):
        key = self.issue()
        path = Path(invoices.BASE_DIR, key)
        original = path.read_bytes()
        number = invoices.load_meta()[key]['invoice_number']
        token = self.remove(key)
        path.write_bytes(b'%PDF-1.4\nother\n%%EOF')
        self.assertEqual(self.restore(token).status_code, 409)
        self.assertNotEqual(path.read_bytes(), original)
        path.unlink()
        same_number = self.issue('28', number=number)
        self.assertEqual(self.restore(token).status_code, 409)
        self.remove(same_number)
        same_content = self.issue('29', pdf=original)
        self.assertEqual(self.restore(token).status_code, 409)
        self.remove(same_content)
        self.assertEqual(self.restore(token).status_code, 200)
        self.assertEqual(path.read_bytes(), original)

    def test_restore_checks_contents_after_an_active_pdf_is_replaced_in_place(self):
        key = self.issue('47.52')
        original = Path(invoices.BASE_DIR, key).read_bytes()
        token = self.remove(key)
        active = self.issue('58.92')
        path = Path(invoices.BASE_DIR, active)
        prior = path.stat()
        self.assertEqual(prior.st_size, len(original))
        invoices.invoice_dedupe_indexes()
        path.write_bytes(original)
        os.utime(path, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        result = self.restore(token)
        self.assertEqual(result.status_code, 409)
        self.assertIn('相同文件', result.get_json()['error'])
        self.assertFalse(Path(invoices.BASE_DIR, key).exists())
        self.assertTrue(Path(invoices.BASE_DIR, '.trash', token + '.pdf').exists())

    def test_recovery_compares_manual_and_extracted_numbers_in_both_directions(self):
        old_number, active_number = uuid4().hex, uuid4().hex
        key = self.issue('21.65', number=old_number)
        token = self.remove(key)
        active = self.issue('42.37', number=active_number)
        with patch.object(invoices, 'invoice_dedupe_indexes', return_value=({old_number: [active]}, {})):
            self.assertEqual(self.restore(token).status_code, 409)
        with patch.object(invoices, 'invoice_dedupe_indexes', return_value=({}, {})), \
                patch.object(invoices, 'extract_invoice_number', return_value=active_number):
            self.assertEqual(self.restore(token).status_code, 409)
        self.assertEqual(self.restore(token).status_code, 200)

    def test_legacy_month_root_restores_without_turning_extraction_into_confirmation(self):
        key = f'2026.12/配件-33.60元-{uuid4().hex}.pdf'
        path = Path(invoices.BASE_DIR, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF')
        self.chen.post('/invoices/api/refresh')
        token = self.remove(key)
        rows = self.chen.get('/invoices/api/trash').get_json()['data']
        self.assertEqual(next(r['status'] for r in rows if r['trash_id'] == token), '未报销')
        self.assertEqual(self.restore(token).status_code, 200)
        row = self.row(key)
        self.assertEqual((row['amount'], row['source']), ('33.60', '文件名'))

    def test_legacy_owner_change_preserves_inferred_month_status_and_original_location(self):
        key = f'2026.8已报/配件-18.30元-{uuid4().hex}.pdf'
        path = Path(invoices.BASE_DIR, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF')
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        old = self.row(key)
        self.assertEqual((old['month'], old['status']), ('2026.8', '已报销'))
        response = self.chen.post('/invoices/api/invoice/update', json={
            **self.ref(key), 'submitter_id': self.owner_id})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()['moved'])
        current = self.row(key, self.owner)
        self.assertEqual((current['month'], current['status']), (old['month'], old['status']))
        self.assertTrue(path.is_file())
        token = self.remove(key)
        rows = self.chen.get('/invoices/api/trash').get_json()['data']
        summary = next(item for item in rows if item['trash_id'] == token)
        self.assertEqual((summary['month'], summary['status']), (old['month'], old['status']))
        self.assertEqual(self.restore(token).status_code, 200)
        self.assertEqual(self.row(key, self.owner)['status'], '已报销')

    def test_uploaded_invoice_revision_checks_original_even_with_reimbursement_key(self):
        key = self.issue()
        before = invoices.load_meta()[key]
        self.assertTrue(before['personal_invoice_key'])
        ref = self.ref(key)
        path = Path(invoices.BASE_DIR, key)
        replacement = b'%PDF-1.4\n% replacement ' + uuid4().hex.encode() + b'\n%%EOF'
        path.write_bytes(replacement)
        for action, fields in (('correct-amount', {'amount': '33.55'}), ('trash', {'reason': '错票'})):
            response = self.chen.post('/invoices/api/invoice/' + action, json={**ref, **fields})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json()['code'], 'INVOICE_CHANGED')
        self.assertEqual(invoices.load_meta()[key], before)
        self.assertEqual(path.read_bytes(), replacement)

    def test_windows_metadata_survives_correction_and_recovery(self):
        key = self.issue()
        raw = invoices.load_meta()
        before = raw.pop(key)
        raw[key.replace('/', '\\')] = before
        invoices.save_json(invoices.META_FILE, raw)
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        result = self.chen.post('/invoices/api/invoice/correct-amount', json={**self.ref(key), 'amount': '28.36'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.restore(self.remove(key)).status_code, 200)
        saved = invoices.load_json(invoices.META_FILE)
        self.assertNotIn(key.replace('/', '\\'), saved)
        for field in ('personal_invoice_key', 'invoice_number', 'submitter_id'):
            self.assertEqual(saved[key][field], before[field])
        self.assertEqual(self.row(key, self.owner)['amount'], '28.36')

    def test_restore_ignores_draft_number_and_metadata_without_pdf(self):
        number = uuid4().hex
        token = self.remove(self.issue(number=number))
        draft = Path(invoices.BASE_DIR, '2026.12', '草稿', uuid4().hex + '.pdf')
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_bytes(b'%PDF-1.4\n% draft\n%%EOF')
        self.addCleanup(draft.unlink, missing_ok=True)
        meta = invoices.load_meta()
        meta[f'2026.12/未报销/{uuid4().hex}.pdf'] = {'invoice_number': number}
        invoices.save_meta(meta)
        with patch.object(invoices, 'invoice_dedupe_indexes',
                          return_value=({number: [os.path.relpath(draft, invoices.BASE_DIR)]}, {})):
            self.assertEqual(self.restore(token).status_code, 200)

    def test_legacy_revision_rejects_replaced_file_even_without_metadata_changes(self):
        key = f'2026.12/配件-14.90元-{uuid4().hex}.pdf'
        path = Path(invoices.BASE_DIR, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF')
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        ref = self.ref(key)
        replacement = b'%PDF-1.4\n% replacement ' + uuid4().hex.encode() + b'\n%%EOF'
        path.write_bytes(replacement)
        result = self.chen.post('/invoices/api/invoice/trash', json={**ref, 'reason': '原件有误'})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.get_json()['code'], 'INVOICE_CHANGED')
        self.assertEqual(path.read_bytes(), replacement)

    def test_restore_rejects_changed_pdf(self):
        key = self.issue()
        token = self.remove(key)
        private = Path(invoices.BASE_DIR, '.trash', token + '.pdf')
        private.write_bytes(b'%PDF-1.4\naltered\n%%EOF')
        self.assertEqual(self.restore(token).status_code, 409)
        self.assertTrue(private.is_file())
        self.assertFalse(Path(invoices.BASE_DIR, key).exists())
        self.assertNotIn(key, invoices.load_meta())

    def test_two_finance_sessions_cannot_overwrite_the_same_revision(self):
        key = self.issue()
        ref = self.ref(key)
        start = Barrier(2, timeout=10)

        def change(client, action, args):
            start.wait()
            return client.post('/invoices/api/invoice/' + action, json={**ref, **args}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            amount = pool.submit(change, self.chen, 'correct-amount', {'amount': '88.00'})
            owner = pool.submit(change, self.admin, 'update', {'submitter_id': self.chen_id})
            self.assertEqual(sorted([amount.result(), owner.result()]), [200, 409])
        row = self.row(key)
        self.assertEqual(len(row['history']), 1)
        self.assertIn((row['amount'], row['submitter_id']), [('88.00', self.owner_id), ('46.50', self.chen_id)])

    def test_failed_filesystem_write_restores_previous_state(self):
        key = self.issue()
        path = Path(invoices.BASE_DIR, key)
        original = path.read_bytes()
        meta = invoices.load_meta()
        for target in ('os.rename', 'modules.invoices.save_meta'):
            with patch(target, side_effect=OSError('synthetic disk failure')):
                self.assertEqual(self.chen.post('/invoices/api/invoice/trash',
                                 json={**self.ref(key), 'reason': '错票'}).status_code, 503)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(invoices.load_meta(), meta)
        token = self.remove(key)
        with patch.object(invoices, 'save_meta', side_effect=OSError('synthetic metadata failure')):
            self.assertEqual(self.restore(token).status_code, 503)
        self.assertFalse(path.exists())
        self.assertNotIn(key, invoices.load_meta())
        self.assertEqual(self.restore(token).status_code, 200)
        self.assertEqual(path.read_bytes(), original)

    def reject_snapshot_writes(self):
        replace = os.replace

        def reject_snapshot(source, destination):
            if os.fspath(destination) == invoices.SNAPSHOT_FILE:
                raise OSError('synthetic snapshot failure')
            return replace(source, destination)

        return patch('os.replace', side_effect=reject_snapshot)

    def test_mixed_snapshot_generations_hide_legacy_rows_without_identity(self):
        key = self.issue()
        snapshot = invoices.load_json(invoices.SNAPSHOT_FILE)
        snapshot.pop('identities')
        snapshot['generation'] = uuid4().hex
        self.addCleanup(self.chen.post, '/invoices/api/refresh')
        invoices.save_json(invoices.SNAPSHOT_FILE, snapshot)
        response = self.owner.get('/invoices/api/invoices', query_string={'id': key})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['X-Invoice-Snapshot-State'], 'updating')
        self.assertEqual(response.get_json()['total'], 0)
        self.assertIsNone(self.row(key, self.chen))

    def test_failed_snapshot_never_resurrects_deleted_invoice(self):
        key = self.issue()
        with self.reject_snapshot_writes():
            token = self.remove(key)
        self.assertIsNone(self.row(key, self.admin))
        self.assertIsNone(self.row(key, self.owner))
        self.assertEqual(self.restore(token).status_code, 200)
        self.assertTrue(self.row(key))

    def test_reused_path_cannot_show_trashed_invoice_details_after_snapshot_failure(self):
        key = self.issue(amount='99.87', number=uuid4().hex)
        new_owner, member_id = self.member('更换归属测试')
        with self.reject_snapshot_writes():
            self.remove(key)
            replacement = self.issue(amount='99.87', number=uuid4().hex)
            self.assertEqual(replacement, key)
            update = self.chen.post('/invoices/api/invoice/update', json={'id': key, 'submitter_id': member_id})
            self.assertEqual(update.status_code, 200)
        self.assertIsNone(self.row(key, new_owner))
        self.assertIsNone(self.row(key, self.chen))
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        self.assertEqual(self.row(key, new_owner)['invoice_number'], invoices.load_meta()[key]['invoice_number'])

    def test_failed_snapshot_does_not_attach_current_revision_to_old_details(self):
        key = self.issue()
        url = '/invoices/api/invoice/update'
        self.assertEqual(self.chen.post(url, json={**self.ref(key), 'notes': '旧备注'}).status_code, 200)
        held = self.ref(key)
        number = uuid4().hex
        with self.reject_snapshot_writes():
            result = self.chen.post(url, json={**held, 'notes': '新备注', 'invoice_number': number,
                                               'tags': ['新标签'], 'category_override': '配件'})
            self.assertEqual(result.status_code, 200)
        self.assertEqual(self.admin.post(url, json={**held, 'notes': '过期修改'}).status_code, 409)
        row = self.row(key, self.admin)
        self.assertEqual((row['notes'], row['invoice_number'], row['tags'], row['category']),
                         ('新备注', number, ['新标签'], '配件'))
        # Simulate a second finance user saving the detail form after the failed publication.
        response = self.admin.post(url, json={
            'id': key, 'revision': row['revision'],
            'submitter_id': self.chen_id, 'notes': row['notes'], 'invoice_number': row['invoice_number'],
            'tags': row['tags'], 'category_override': row['category'],
        })
        self.assertEqual(response.status_code, 200)
        saved = invoices.load_meta()[key]
        self.assertEqual((saved['notes'], saved['invoice_number'], saved['tags'], saved['category_override']),
                         ('新备注', number, ['新标签'], '配件'))

    def test_reused_legacy_path_never_combines_old_details_with_new_owner(self):
        new_owner, new_id = self.member('历史票新提交人')
        filename = f'配件-12.00元-{uuid4().hex}.pdf'
        old = '2026.12/未报销/' + filename
        other = '2026.12/正在报销/' + filename
        meta = invoices.load_meta()
        for key, owner, note, cents in ((old, self.owner_id, '旧票专属', 1200), (other, new_id, '新票', 3400)):
            path = Path(invoices.BASE_DIR, key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF')
            meta[key] = dict(filename=filename, submitter_id=owner, notes=note, confirmed_amount_cents=cents,
                             month='2026.12', status=key.split('/')[1])
        invoices.save_meta(meta)
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        ref = self.ref(other)
        self.assertEqual(self.row(old, self.owner)['notes'], '旧票专属')
        with self.reject_snapshot_writes():
            self.remove(old)
            moved = self.chen.post('/invoices/api/invoice/update', json={**ref, 'status': '未报销'})
            self.assertEqual(moved.status_code, 200)
            self.assertEqual(moved.get_json()['id'], old)
        self.assertIsNone(self.row(old, new_owner))
        self.assertIsNone(self.row(old, self.chen))
        self.assertIsNone(self.row(other, new_owner))
        self.assertNotIn(filename, self.admin.get('/invoices/api/export/download').get_data(as_text=True))
        self.assertEqual(new_owner.get('/invoices/api/stats').get_json()['total_count'], 0)
        self.assertEqual(self.chen.post('/invoices/api/refresh').status_code, 200)
        current = self.row(old, new_owner)
        self.assertEqual((current['notes'], current['amount']), ('新票', '34.00'))

    def test_archives_exclude_pdfs_outside_the_active_invoice_catalog(self):
        root = Path(invoices.BASE_DIR)
        filename = f'配件-19.90元-{uuid4().hex}.pdf'
        active = ['2026.12/' + filename, '2026.12/已报销/' + filename, '历史/归档/' + filename]
        outside = [filename, '2026.12/草稿/' + filename, '2026.12/已报销/草稿/' + filename]
        for name in active + outside:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'%PDF-1.4\n% ' + uuid4().hex.encode() + b'\n%%EOF')
            self.addCleanup(path.unlink, missing_ok=True)
        rows = invoices.scan_invoices(persist_cache=False)
        self.assertEqual({r['id'] for r in rows if r['filename'] == filename}, set(active))
        with self.admin.get('/invoices/api/export_zip') as response, zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual({n for n in archive.namelist() if n.endswith(filename)}, set(active))

    def test_command_line_export_shares_private_directory_filter(self):
        key = self.issue(number=uuid4().hex)
        self.remove(key)
        out = io.BytesIO()
        invoice_storage.write_invoice_archive(invoices.BASE_DIR, out)
        with zipfile.ZipFile(out) as archive:
            self.assertNotIn(key, archive.namelist())
            self.assertFalse(any(name.startswith('.trash/') for name in archive.namelist()))
