"""Private recovery files. Callers must hold the existing invoice file lock."""
import hashlib
import logging
import os
import re


def path(base, name=''):
    root = os.path.join(os.path.realpath(base), '.trash')
    candidate = os.path.join(root, name) if name else root
    if os.path.realpath(candidate) != candidate:
        raise RuntimeError('回收站路径异常')
    return candidate


def digest(pdf):
    with open(pdf, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def discard_manifest(info):
    try:
        os.remove(info)
    except OSError as exc:
        logging.warning('回收站文件已移出，附属清单未清理: %s', exc)


def list_tokens(base):
    """Only complete pairs are eligible. Read manifests on the requested page."""
    root = path(base)
    files = []
    if os.path.isdir(root):
        with os.scandir(root) as entries:
            for item in entries:
                if re.fullmatch(r'[0-9a-f]{32}\.json', item.name):
                    token = item.name[:-5]
                    if os.path.isfile(path(base, token + '.pdf')):
                        files.append((item.stat().st_mtime_ns, token))
    return [token for _, token in sorted(files, reverse=True)]


def summary(invoice, event):
    row = {field: invoice[field] for field in ('filename', 'month', 'status', 'submitter', 'submitter_id',
                                               'invoice_number', 'vendor', 'amount_cents', 'source')}
    row.update({field: event[field] for field in ('trash_id', 'actor', 'actor_id', 'at', 'reason')})
    row['amount'] = str(invoice['amount'])
    return row
