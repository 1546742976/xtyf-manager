"""Number-only duplicate queries preserve finance and upload ownership rules."""
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from test_tasks import app_module
from modules import invoices


class TestInvoiceDuplicateQueries(unittest.TestCase):
    def setUp(self):
        self.admin = app_module.app.test_client()
        self.admin.post('/login', json={'username': 'admin', 'password': 'ci-test-password-only'})

    def upload_number(self, number):
        pdf = io.BytesIO()
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        canvas = Canvas(pdf)
        canvas.setFont('STSong-Light', 12)
        canvas.drawString(60, 700, '发票号码：' + number)
        canvas.drawString(60, 650, uuid4().hex)
        canvas.save()
        pdf.seek(0)
        return self.admin.post('/invoices/api/upload', data={'file': (pdf, 'number.pdf')}).get_json()

    def test_batch_uses_pdf_number_even_if_the_first_display_number_was_edited(self):
        first, second = [str(int(uuid4().hex[:15], 16)).zfill(20) for _ in range(2)]
        items = [dict(tmp_path=self.upload_number(number)['tmp_path'], month='2026.10',
                      amount='1.00', submitter_id=1, invoice_number=second)
                 for number in (first, first, second)]
        result = self.admin.post('/invoices/api/upload/confirm/batch', json={'items': items}).get_json()
        self.assertEqual([item['status'] for item in result['results']], ['ok', 'error', 'ok'])
        self.assertEqual(result['results'][1]['code'], 'DUPLICATE')

    def test_delete_needs_a_completed_scan(self):
        url = '/invoices/api/job/start'
        self.assertEqual(self.admin.post(url, json={'type': 'delete_dups'}).status_code, 400)
        missing = self.admin.post(url, json={'type': 'delete_dups', 'scan_id': uuid4().hex})
        self.assertEqual(missing.status_code, 409)

    def test_finance_can_find_pdf_invoice_number_without_a_path(self):
        number = str(int(uuid4().hex[:15], 16)).zfill(20)
        upload = self.upload_number(number)
        confirmed = self.admin.post('/invoices/api/upload/confirm', json={
            'tmp_path': upload['tmp_path'], 'month': '2026.10', 'amount': '3.00',
            'invoice_number': number, 'submitter_id': 1}).get_json()
        self.assertTrue(confirmed['success'], confirmed)
        result = self.admin.get('/invoices/api/check-duplicate', query_string={'invoice_number': number}).get_json()
        self.assertTrue(any(item['path'].replace('\\', '/') == confirmed['rel_path']
                            for item in result['duplicates']), result)
        import builtins
        real_open = builtins.open

        def forbid_pdf(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and os.fspath(path).lower().endswith('.pdf'):
                raise AssertionError('unchanged duplicate index reread PDF')
            return real_open(path, *args, **kwargs)

        with patch('builtins.open', side_effect=forbid_pdf):
            cached = self.admin.get('/invoices/api/check-duplicate', query_string={'invoice_number': number})
            self.assertEqual(cached.get_json(), result)
        moved = self.admin.post('/invoices/api/invoice/update', json={
            'id': confirmed['rel_path'], 'month': '2026.11', 'invoice_number': '99999999999999999999'}).get_json()
        self.assertTrue(moved['success'])
        refreshed = self.admin.get('/invoices/api/check-duplicate', query_string={'invoice_number': number}).get_json()
        self.assertEqual([item['path'] for item in refreshed['duplicates']], [moved['rel_path']])
        # Manual display corrections do not silently replace the PDF-number rule.
        manual = self.admin.get('/invoices/api/check-duplicate', query_string={'invoice_number': '99999999999999999999'})
        self.assertEqual(manual.get_json()['duplicates'], [])

    def test_member_cannot_query_number_without_own_upload(self):
        name = 'invoice-query-' + uuid4().hex[:10]
        self.admin.post('/api/member', json={'name': name, 'username': name,
                                           'password': 'invoice-query-test', 'role': 'member'})
        member = app_module.app.test_client()
        member.post('/login', json={'username': name, 'password': 'invoice-query-test'})
        response = member.get('/invoices/api/check-duplicate', query_string={'invoice_number': '12345678901234567890'})
        self.assertEqual(response.status_code, 403)


class TestDuplicatePreview(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(invoices, BASE_DIR=str(root), META_FILE=str(root / 'meta.json'),
                                         CACHE_FILE=str(root / 'cache.json')))
        self.enterContext(patch.object(invoices, 'extract_invoice_number', return_value='1234567890'))
        self.enterContext(patch.object(invoices, '_update_job'))
        self.folder = root / '2026.10'
        self.folder.mkdir()
        for i, name in enumerate(('Z.pdf', 'B.pdf', 'C.pdf'), 1):
            path = self.folder / name
            path.write_bytes(b'%PDF-1.4\nsame')
            os.utime(path, (1700000000 + i, 1700000000 + i))
        other = self.folder / '未入库'
        other.mkdir()
        (other / 'ignore.pdf').write_bytes(b'%PDF-1.4\nsame')

    def test_legacy_files_are_hashed_and_only_previewed_copies_are_deleted(self):
        copies = invoices.check_duplicates('2026.10/Z.pdf')
        self.assertEqual({item['path'] for item in copies if item['type'] == '文件内容完全相同'},
                         {'2026.10/B.pdf', '2026.10/C.pdf'})
        invoices.save_meta({'2026.10/C.pdf': {'personal_invoice_key': 'paid'}})
        with patch.object(invoices, '_allocated_invoice_keys', return_value={'paid'}):
            preview = invoices._do_scan_dups('scan')
            self.assertEqual(preview['delete_paths'], ['2026.10/B.pdf'])
            scan = dict(status='done', type='scan_dups', result=preview)
            with patch.object(invoices.invoice_jobs, 'get_job', return_value=scan):
                result = invoices._do_delete_dups('delete', 'scan')
        self.assertEqual(result['deleted_paths'], ['2026.10/B.pdf'])
        self.assertEqual({p.name for p in self.folder.rglob('*.pdf')}, {'Z.pdf', 'C.pdf', 'ignore.pdf'})

    def test_replaced_pdf_with_same_size_and_timestamp_aborts_entire_delete(self):
        scan = dict(status='done', type='scan_dups', result=invoices._do_scan_dups('scan'))
        path = self.folder / 'C.pdf'
        stamp = path.stat()
        path.write_bytes(b'%PDF-1.4\nedit')
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with patch.object(invoices.invoice_jobs, 'get_job', return_value=scan):
            with self.assertRaises(invoices.DuplicatePreviewChanged):
                invoices._do_delete_dups('delete', 'scan')
        self.assertEqual(len(list(self.folder.glob('*.pdf'))), 3)
