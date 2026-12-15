# -*- coding: utf-8 -*-
"""
发票管理模块（Flask Blueprint，路径前缀 /invoices）

来源：由独立版"发票管理系统 v6"（原 发票/app.py，约 2160 行）机械转换而来，
      核心业务逻辑保持不变，做了以下集成适配：

  [1] BASE_DIR 指向 data/invoices（数据与代码分离，部署时不被覆盖）
  [2] Windows 的 os.startfile（本地打开文件）改为浏览器预览：
      /api/open_file 返回可预览 URL；/file/<path> 直接下发 PDF
  [3] 前端 fetch / EventSource 路径统一加 /invoices 前缀
  [4] 权限体系：
      - before_request 守卫：登录即可访问（页面级）
      - finance_required：导出/整理/查重/批量/删除等管理接口需 invoices.manage 权限
      - 数据级：成员在列表/统计/预览接口中按 submitter_id==本人 ID 过滤
  [5] 上传入库时服务端强制 submitter=登录人、status=未报销（防伪造）
  [6] 元数据键统一用正斜杠（兼容从 Windows 迁移的老数据，启动时自动归一化）
  [7] 后台任务与审计保存至 data.db，跨进程文件锁串行执行，SSE 从数据库读取进度
  [8] 新增 /api/export_zip：一键打包全部发票下载（排除 .uploads、往届发票.zip）

前端：templates/invoices.html 由 Jinja2 渲染，通过 tojson 注入
      window.IS_FINANCE / window.ME_NAME，保证用户名的脚本上下文转义。
      "成员视角"与"财务视角"仅控制显示；数据权限继续由后端校验。
"""
import os
import re
import json
import logging
import csv
import io
import shutil
import sqlite3
import hashlib
import hmac
import uuid
import time
import threading
import tempfile
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from functools import wraps
from flask import (Blueprint, Response, current_app, g, has_request_context, jsonify, redirect, request, render_template,
                   send_file)
from urllib.parse import quote

from common import ROLE_NAMES, current_user, get_db
from modules.security import can_correct_invoices, has_permission
from modules import invoice_jobs, invoice_trash
from modules.invoice_storage import InvoiceFileLock, write_invoice_archive
from modules.csv_security import safe_csv_cell
from modules.money import MAX_CENTS, to_cents, format_cents, decimal_amount, money_fields, money_json
from modules.invoice_validation import validate_fields

BASE_DIR = os.environ.get(
    'INVOICES_DIR',
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'invoices'),
)
os.makedirs(BASE_DIR, exist_ok=True)
# _safe_join resolves Windows 8.3 names and directory aliases. Derive all
# relative invoice IDs from the same root so edits keep the original key.
BASE_DIR = os.path.realpath(BASE_DIR)
CACHE_FILE = os.path.join(BASE_DIR, '.invoice_cache.json')
META_FILE = os.path.join(BASE_DIR, '.invoice_meta.json')
SNAPSHOT_FILE = os.path.join(BASE_DIR, '.invoice_snapshot.json')
SNAPSHOT_STATE_FILE = os.path.join(BASE_DIR, '.invoice_snapshot_state.json')
UPLOAD_DIR = os.path.join(BASE_DIR, '.uploads')

bp = Blueprint('invoices', __name__)

STATUS_NAMES = ['未报销', '正在报销', '已报销']
PERSONAL_STATUS_NAMES = ['未个人报销', '已个人报销']
MONTH_PATTERN = re.compile(r'^(\d{4}\.\d{1,2})$')
SKIP_DIRS = {'__pycache__', '.uploads'}


# ---- 权限判断：是否获发票管理授权（即发票模块的"财务视角"）----
def _is_finance(user=None):
    user = user or current_user()
    return has_permission('invoices.manage', user)


# ---- 装饰器：仅获发票管理授权的人可调用（导出/整理/查重/批量/维护类接口）----
def finance_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _is_finance():
            return jsonify({'success': False, 'error': '无权限'}), 403
        return view(*args, **kwargs)
    return wrapper


def corrector_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not can_correct_invoices(current_user()):
            return jsonify(success=False, error='仅指定的发票纠错人可操作'), 403
        return view(*args, **kwargs)
    return wrapper


# ---- 数据级权限：未获财务授权者仅能查看 submitter_id 为本人的发票文件 ----
def _submitter_id(name):
    """新记录仅绑定姓名唯一的有效账号，重名不擅自认领。"""
    if not isinstance(name, str) or not name.strip():
        return 0
    rows = get_db().execute(
        "SELECT id FROM members WHERE name=?", (name.strip(),)
    ).fetchall()
    return rows[0]['id'] if len(rows) == 1 else 0


def _belongs_to_user(entry, user):
    """Names are display snapshots, never authorization evidence."""
    owner_id = entry.get('submitter_id')
    return bool(user and type(owner_id) is int and owner_id > 0 and owner_id == user['id'])


def _resolve_submitter(data, existing=None):
    """Prefer explicit IDs; preserve established ownership on legacy unchanged-name edits."""
    if 'submitter_id' in data:
        member_id = data['submitter_id']
        if type(member_id) is not int or not 0 <= member_id <= 2**63 - 1:
            raise ValueError('提交人成员 ID 不合法')
        if member_id == 0:
            return '', 0
        row = get_db().execute('SELECT id,name FROM members WHERE id=?', (member_id,)).fetchone()
        if row is None:
            raise ValueError('提交人成员不存在')
        return row['name'], row['id']
    name = data.get('submitter', '')
    if not isinstance(name, str):
        raise ValueError('提交人必须是文本')
    name = name.strip()
    if existing and name == existing.get('submitter', ''):
        return name, existing.get('submitter_id') or 0
    if not name:
        return '', 0
    member_id = _submitter_id(name)
    if not member_id:
        raise ValueError('提交人姓名不唯一或没有对应账号，请选择带成员 ID 的提交人')
    return name, member_id


def migrate_invoice_owners(db):
    """Bind unambiguous historical names once; unresolved invoices stay finance-only."""
    with _invoice_lock:
        db.execute('BEGIN IMMEDIATE')
        try:
            if db.execute('SELECT 1 FROM security_migrations WHERE version=2').fetchone():
                db.commit()
                return
            by_name = {}
            for member_id, name in db.execute('SELECT id,name FROM members'):
                by_name.setdefault(name.strip(), []).append(member_id)
            meta = load_meta()
            known_ids = {member_id for ids in by_name.values() for member_id in ids}
            for entry in meta.values():
                owner_id = entry.get('submitter_id')
                if owner_id is not None:
                    if isinstance(owner_id, str) and owner_id.isascii() and owner_id.isdigit():
                        owner_id = int(owner_id)
                    entry['submitter_id'] = owner_id if type(owner_id) is int and owner_id in known_ids else 0
                    continue
                candidates = by_name.get(str(entry.get('submitter') or '').strip(), [])
                entry['submitter_id'] = candidates[0] if len(candidates) == 1 else 0
                entry['ownership_source'] = 'legacy_unique_name' if len(candidates) == 1 else 'needs_confirmation'
            save_meta(meta)
            db.execute('INSERT INTO security_migrations VALUES(2)')
            db.commit()
        except Exception:
            db.rollback()
            raise


def _user_can_view(rel_path):
    user = current_user()
    if _is_finance(user):
        return True
    rel = (rel_path or '').replace('\\', '/')
    meta = load_meta()
    for key, value in meta.items():
        if key.replace('\\', '/') == rel and _belongs_to_user(value, user):
            return True
    return False

# ========== 后台任务管理 ==========
_invoice_lock = InvoiceFileLock(os.path.join(BASE_DIR, '.invoice.lock'))
# Upper bound for a request waiting on the shared invoice lock. Without it a
# stuck holder parks every worker thread until the process is restarted.
_INVOICE_LOCK_TIMEOUT = float(os.environ.get('INVOICE_LOCK_TIMEOUT', '30'))
_worker_guard = threading.Lock()
_worker_thread = None
_worker_pid = None
_worker_wakeup = threading.Event()
_sse_guard = threading.Lock()
_sse_members = set()


def _reset_worker_after_fork():
    global _worker_guard, _worker_thread, _worker_pid, _worker_wakeup
    global _sse_guard, _sse_members
    _worker_guard = threading.Lock()
    _worker_thread = None
    _worker_pid = None
    _worker_wakeup = threading.Event()
    _sse_guard = threading.Lock()
    _sse_members = set()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_worker_after_fork)


def start_invoice_worker():
    """One dispatcher per process; the shared file lock elects the executor."""
    global _worker_thread, _worker_pid
    with _worker_guard:
        if _worker_pid == os.getpid() and _worker_thread and _worker_thread.is_alive():
            return
        _worker_pid = os.getpid()
        _worker_thread = threading.Thread(target=_invoice_worker, name='invoice-queue', daemon=True)
        _worker_thread.start()


def _invoice_worker():
    handlers = {'scan_dups': _do_scan_dups, 'organize': _do_organize,
                'refresh': _do_refresh, 'delete_dups': _do_delete_dups}
    while True:
        claimed = None
        try:
            if _invoice_lock.acquire(blocking=False):
                try:
                    if not os.path.exists(SNAPSHOT_FILE) and not os.path.exists(SNAPSHOT_STATE_FILE):
                        _begin_invoice_snapshot()
                        _publish_invoice_snapshot()
                    claimed = invoice_jobs.recover_and_claim()
                    if claimed:
                        _begin_invoice_snapshot()
                        try:
                            result = handlers[claimed['type']](claimed['id'])
                        except Exception as exc:
                            _fail_invoice_snapshot()
                            logging.exception('Invoice job failed: %s', claimed['id'])
                            invoice_jobs.finish_job(claimed['id'], error=exc)
                        else:
                            _publish_invoice_snapshot()
                            invoice_jobs.finish_job(claimed['id'], result=result)
                finally:
                    _invoice_lock.release()
        except Exception:
            logging.exception('Invoice queue dispatch failed; will retry')
        # Yield between jobs so pending browser writes can acquire the file lock.
        _worker_wakeup.wait(0.2 if claimed else 2)
        _worker_wakeup.clear()


def _update_job(jid, progress, message):
    invoice_jobs.update_job(jid, progress, message)


def _job_sse(jid, user_id, session_version):
    """Read persisted progress without blocking invoice writes or other workers."""
    with _sse_guard:
        if user_id in _sse_members or len(_sse_members) >= 4:
            return jsonify(error='进度连接已达上限，请稍后重试或查看任务列表', reason='sse_capacity'), 429, {'Retry-After': '5'}
        _sse_members.add(user_id)
    released = False

    def release():
        nonlocal released
        with _sse_guard:
            if not released:
                _sse_members.discard(user_id)
                released = True

    def generate():
        previous = None
        started = heartbeat = time.monotonic()
        try:
            while time.monotonic() - started < 30:
                if not invoice_jobs.actor_is_current(user_id, session_version):
                    yield 'data: ' + json.dumps({'status': 'error', 'message': '登录或财务授权已失效'}, ensure_ascii=False) + '\n\n'
                    break
                job = invoice_jobs.get_job(jid)
                if job is None:
                    yield 'data: ' + json.dumps({'status': 'error', 'message': '任务不存在'}, ensure_ascii=False) + '\n\n'
                    break
                payload = {key: job[key] for key in ('id', 'type', 'status', 'progress', 'message')}
                if job['status'] in invoice_jobs.TERMINAL:
                    payload['result'] = job['result']
                encoded = json.dumps(payload, ensure_ascii=False)
                if encoded != previous:
                    yield f'data: {encoded}\n\n'
                    previous = encoded
                    heartbeat = time.monotonic()
                elif time.monotonic() - heartbeat >= 5:
                    yield ': keep-alive\n\n'
                    heartbeat = time.monotonic()
                if job['status'] in invoice_jobs.TERMINAL:
                    break
                time.sleep(1)
        finally:
            release()
    response = Response(generate(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})
    response.call_on_close(release)  # Also releases a response never iterated by WSGI.
    return response


def _normalize_month(s):
    if not s: return s
    parts = s.split('.')
    if len(parts) == 2:
        try: return f"{parts[0]}.{int(parts[1])}"
        except ValueError: return s
    return s


def _validated_invoice_month(value):
    """Accept only real invoice folders; canonicalize e.g. 2026.01 -> 2026.1."""
    if not isinstance(value, str):
        raise ValueError('月份格式无效，应为 YYYY.M')
    value = value.strip()
    if value == '未归类':
        return value
    matched = MONTH_PATTERN.fullmatch(value)
    if not matched or not 1 <= int(matched.group(1).split('.')[1]) <= 12:
        raise ValueError('月份格式无效，应为 YYYY.M（1-12 月）')
    return _normalize_month(value)


def _validated_invoice_date(value):
    """Keep manually corrected issue dates separate from filename/PDF parsing."""
    if not isinstance(value, str):
        raise ValueError('开票日期格式无效')
    if not value:
        return ''
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('开票日期格式无效，应为 YYYY-MM-DD')
    try:
        datetime.strptime(value, '%Y-%m-%d')
    except ValueError as exc:
        raise ValueError('开票日期不是有效日期') from exc
    return value


def _file_hash(filepath):
    """计算文件 MD5 用于精确去重"""
    h = hashlib.md5()
    try:
        with open(filepath, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b''):
                h.update(chunk)
    except:
        return ''
    return h.hexdigest()


# ---- JSON 读写（.invoice_meta.json 元数据 / .invoice_cache.json 金额缓存）----
def load_json(path, default=None, *, decimal_numbers=False):
    if default is None: default = {}
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f, parse_float=Decimal) if decimal_numbers else json.load(f)
        except (ValueError, OSError) as exc:
            raise RuntimeError(f'无法读取发票元数据文件：{os.path.basename(path)}') from exc
    return default


def save_json(path, data):
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path), suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


load_meta = lambda: load_json(META_FILE)
def save_meta(data):
    if load_meta() != data:
        _snapshot_before_mutation()
    save_json(META_FILE, data)
def load_cache():
    cache = load_json(CACHE_FILE, decimal_numbers=True)
    for key, entry in cache.items():
        if not isinstance(entry, dict):
            raise RuntimeError(f'发票金额缓存格式错误：{key}')
        if 'amount_cents' in entry:
            cents = entry['amount_cents']
            if type(cents) is not int or not 0 <= cents <= MAX_CENTS:
                raise RuntimeError(f'发票缓存分值无效：{key}')
            entry['amount'] = Decimal(format_cents(cents))
        elif entry.get('amount') is not None:
            try:
                entry['legacy_amount'] = str(entry['amount'])
                entry['amount'] = decimal_amount(entry['amount'])
            except ValueError as exc:
                raise RuntimeError(f'发票历史金额无效：{key}') from exc
    return cache


def save_cache(cache):
    encoded = {}
    for key, value in cache.items():
        entry = dict(value)
        amount = entry.pop('amount', None)
        if amount is not None:
            entry['amount_cents'] = to_cents(amount)
        encoded[key] = entry
    save_json(CACHE_FILE, encoded)


def _migrate_cache_amounts():
    raw = load_json(CACHE_FILE, decimal_numbers=True)
    if any(isinstance(entry, dict) and entry.get('amount') is not None for entry in raw.values()):
        save_cache(load_cache())


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def is_skipped(name):
    return name.startswith('.') or name in SKIP_DIRS


# ---- 路径安全：拼接路径并校验结果仍在数据目录内（防目录穿越）----
def _safe_join(*parts):
    """安全拼接路径: 解析真实路径并确保位于 BASE_DIR 内, 否则返回 None"""
    base = os.path.realpath(BASE_DIR)
    p = os.path.realpath(os.path.join(BASE_DIR, *parts))
    if p != base and not p.startswith(base + os.sep):
        return None
    return p


# ---- 相对路径合法性校验：拒绝绝对路径/盘符/.. 组件 ----
def _is_safe_rel(rel):
    """校验客户端传入的相对路径: 无 '..' 组件且无盘符/绝对路径特征"""
    if not rel or '\x00' in rel:
        return False
    s = rel.replace('\\', '/')
    if s.startswith('/') or re.match(r'^[A-Za-z]:', s):
        return False
    return '..' not in [p for p in s.split('/') if p]


def _active_pdf_path(rel):
    """One canonical, non-private path per invoice, including on Windows."""
    if not isinstance(rel, str) or not _is_safe_rel(rel) or not rel.lower().endswith('.pdf'):
        return None
    rel = rel.replace('\\', '/')
    parts = rel.split('/')
    if len(parts) < 2 or ':' in rel or any(not part or is_skipped(part) for part in parts[:-1]):
        return None
    path = _safe_join(rel)
    if not path or os.path.relpath(path, os.path.realpath(BASE_DIR)).replace('\\', '/') != rel:
        return None
    return path


def _user_upload_dir():
    """上传暂存文件按成员 ID 隔离。"""
    directory = os.path.join(UPLOAD_DIR, str(current_user()['id']))
    ensure_dir(directory)
    return directory


def _own_temp_path(rel):
    """仅允许操作本人的普通临时 PDF 文件。"""
    if not isinstance(rel, str) or not _is_safe_rel(rel):
        return None
    path = _safe_join(rel)
    if not path or not path.lower().endswith('.pdf'):
        return None
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(_user_upload_dir()):
        return None
    return path if os.path.isfile(path) else None


def _save_temp_pdf(file):
    safe_name = re.sub(r'[\\/:*?"<>|]', '_', file.filename)
    path = os.path.join(_user_upload_dir(), uuid.uuid4().hex + '_' + safe_name)
    file.save(path)
    with open(path, 'rb') as stream:
        valid_pdf = stream.read(5) == b'%PDF-'
    if not valid_pdf:
        os.remove(path)
        raise ValueError('文件不是有效的 PDF 格式')
    return path


def _visible_duplicates(items):
    """成员只看到重复类型，不泄漏其他成员的路径。"""
    if _is_finance():
        return items
    return [{'type': entry.get('type', '重复发票'), 'path': ''} for entry in items]


def _valid_amount(value):
    try:
        return decimal_amount(value)
    except ValueError:
        return None


def _migrate_cache_key(old_rel, new_rel):
    """文件移动后把金额缓存键从旧路径迁移到新路径"""
    try:
        cache = load_cache()
        old_norm = os.path.normcase(old_rel.replace('\\', '/'))
        for k in list(cache.keys()):
            if os.path.normcase(k.replace('\\', '/')) == old_norm:
                cache[new_rel] = cache.pop(k)
                save_cache(cache)
                break
    except Exception:
        pass


def cleanup_uploads(max_age_hours=24 * 7):
    """把 .uploads 中超过时长的孤儿临时文件移入 _待清理 子文件夹(隔离, 不直接删除)"""
    if not os.path.isdir(UPLOAD_DIR):
        return 0
    quarantine = os.path.join(UPLOAD_DIR, '_待清理')
    ensure_dir(quarantine)
    moved = 0
    cutoff = time.time() - max_age_hours * 3600
    for root, dirs, files in os.walk(UPLOAD_DIR):
        dirs[:] = [d for d in dirs if d != '_待清理']
        for name in files:
            fp = os.path.join(root, name)
            if not os.path.isfile(fp) or os.path.islink(fp) or os.path.getmtime(fp) >= cutoff:
                continue
            try:
                shutil.move(fp, os.path.join(quarantine, uuid.uuid4().hex + '_' + name))
                moved += 1
            except OSError:
                pass
    return moved


def _remove_empty_dirs(path):
    """递归删除空目录（从叶子向上）"""
    removed = 0
    try:
        for entry in sorted(os.listdir(path), reverse=True):
            fp = os.path.join(path, entry)
            if os.path.isdir(fp) and not is_skipped(entry):
                removed += _remove_empty_dirs(fp)
        if not os.listdir(path):
            try:
                os.rmdir(path)
                removed += 1
            except OSError:
                pass
    except PermissionError:
        pass
    return removed


# ===================== PDF 解析 =====================

# ---- PDF 文本提取（pdfplumber）----
def _read_pdf_text(filepath):
    try:
        import pdfplumber
        with pdfplumber.open(filepath) as pdf:
            parts = []
            for page in pdf.pages:
                t = page.extract_text()
                if t: parts.append(t)
            return ' '.join(parts)
    except Exception:
        return ''


# ---- 从 PDF 内容提取价税合计金额 ----
def extract_amount_from_pdf(filepath):
    text = _read_pdf_text(filepath)
    if not text: return None
    for pat in [
        r'价税合计[（(]大写[）)][^¥]*[¥￥]\s*([\d,]+\.?\d*)',
        r'价税合计.*?[¥￥]\s*([\d,]+\.?\d*)',
    ]:
        m = re.search(pat, text)
        if m:
            try: return decimal_amount(m.group(1).replace(',', ''))
            except ValueError: continue
    return None


# ---- 从 PDF 内容提取发票号码 ----
def extract_invoice_number(filepath):
    text = _read_pdf_text(filepath)
    if not text: return None
    m = re.search(r'发票号码[：:]\s*(\d{10,30})', text)
    if m: return m.group(1).strip()
    return None


def extract_invoice_info(filepath):
    text = _read_pdf_text(filepath)
    result = {'amount': None, 'date': '', 'month': '', 'vendor': '', 'invoice_number': ''}

    n = re.search(r'发票号码[：:]\s*(\d{10,30})', text)
    if n: result['invoice_number'] = n.group(1).strip()

    for pat in [r'价税合计[（(]大写[）)][^¥]*[¥￥]\s*([\d,]+\.?\d*)',
                r'价税合计.*?[¥￥]\s*([\d,]+\.?\d*)']:
        m = re.search(pat, text)
        if m:
            try: result['amount'] = decimal_amount(m.group(1).replace(',', '')); break
            except ValueError: continue

    # 开票日期: 容忍 "2026年 07月03日" / "2026-07-03" / "2026/07/03" 等空格与分隔符变体
    m = re.search(r'开票日期[：:]\s*(\d{4})\s*[年/\-.]\s*(\d{1,2})\s*[月/\-.]\s*(\d{1,2})\s*日?', text)
    if m:
        result['date'] = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        result['month'] = _normalize_month(f"{m.group(1)}.{int(m.group(2))}")

    # 销售方名称: 兼容数电票竖版布局 "销 名称：xxx" (销/售/方 分散、名称带空格)
    vendor = ''
    m = re.search(r'销\s*售?\s*方?\s*信息?\s*名称[：:]\s*([^\n]+)', text)
    if not m:
        m = re.search(r'销\s*售?\s*方.*?名称[：:]\s*([^\n]+)', text, re.DOTALL)
    if m:
        vendor = re.sub(r'\s+', '', m.group(1)).strip()
        end = re.search(r'(有限责任公司|有限公司|公司|商行|经营部|中心|商店|工厂|销售部|旗舰店|专营店|店|厂|社)', vendor)
        if end: vendor = vendor[:end.end()]
    if not vendor:
        # 兜底: 取文本中最后一个 "名称: xxx公司" 样式(销售方通常在购买方之后)
        names = re.findall(r'名称[：:]\s*([\u4e00-\u9fa5A-Za-z0-9（）()\s]{2,40}?(?:公司|商行|经营部|中心|商店|旗舰店|专营店|工厂|厂|店|社))', text)
        if names:
            vendor = re.sub(r'\s+', '', names[-1]).strip()
    result['vendor'] = vendor

    return result


# ===================== 文件名解析 =====================

# ---- 文件名解析：标准命名 {类别}-{金额}元-{供应商}-{发票号}-{日期}-发票.pdf ----
def parse_invoice_filename(filename):
    if not filename.lower().endswith('.pdf'): return None
    name = filename[:-4]
    # {序号-}{类别}-{金额}元-{供应商}[-{发票号}]-{日期}-发票
    m = re.match(r'^(\d+-)?(.+?)-([\d,.]+)元-(.+?)(?:-(\d{10,30}))?-(\d{4}\.\d{2}\.\d{2})-发票$', name)
    if m:
        return {'seq': m.group(1).rstrip('-') if m.group(1) else '',
                'category': m.group(2), 'amount': decimal_amount(m.group(3).replace(',', '')),
                'vendor': m.group(4), 'date': m.group(6).replace('.', '-'), 'from_filename': True}
    m2 = re.search(r'([\d,.]+)元', name)
    if m2:
        return {'seq': '', 'category': '', 'amount': decimal_amount(m2.group(1).replace(',', '')),
                'vendor': name, 'date': '', 'from_filename': True}
    return {'seq': '', 'category': '', 'amount': Decimal('0.00'), 'vendor': name, 'date': '', 'from_filename': False}


# ---- 金额取值优先级：文件名 → 金额缓存 → 实时解析 PDF ----
def resolve_amount(inv, use_cache=True, cache=None):
    """解析单张发票金额；缓存由 scan_invoices 统一持有，避免逐张读写整个 JSON。

    返回 (金额, 来源, 本次是否新增缓存条目)。不传 cache 时保持单次调用的旧行为。
    """
    owns_cache = cache is None
    if not use_cache:
        cache = {}
    elif owns_cache:
        cache = {k.replace('\\', '/'): v for k, v in load_cache().items()}
    key = inv['id'].replace('\\', '/')
    if inv.get('from_filename') and inv['amount'] > 0:
        return inv['amount'], '文件名', False
    if key in cache and cache[key].get('amount') is not None:
        return cache[key]['amount'], 'PDF(缓存)', False
    filepath = os.path.join(BASE_DIR, inv.get('rel_path', ''))
    if os.path.isfile(filepath):
        pdf_amount = extract_amount_from_pdf(filepath)
        if pdf_amount is not None:
            if use_cache:
                cache[key] = {'amount': pdf_amount, 'vendor': inv['vendor'],
                              'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
                if owns_cache:
                    save_cache(cache)
            return pdf_amount, 'PDF', use_cache
    return inv.get('amount', Decimal('0.00')), '未知', False


# ===================== 文件夹管理 =====================

# ---- 预创建 月份/状态 目录骨架 ----
def build_folder_structure():
    for entry in os.listdir(BASE_DIR):
        if not os.path.isdir(ep := os.path.join(BASE_DIR, entry)): continue
        if is_skipped(entry): continue
        if MONTH_PATTERN.match(entry):
            for status in STATUS_NAMES:
                ensure_dir(os.path.join(ep, status))


class InvoiceRollbackError(RuntimeError):
    """The on-disk invoice and its metadata need manual reconciliation."""


def _commit_invoice_moves(meta, moves):
    """Write metadata once per edit. Compensate earlier renames on any failure."""
    completed = []
    try:
        for source, destination in moves:
            if os.path.lexists(destination):
                raise FileExistsError(destination)
            ensure_dir(os.path.dirname(destination))
            _snapshot_before_mutation(source, destination)
            os.rename(source, destination)
            completed.append((source, destination))
        save_meta(meta)
    except Exception:
        failed = False
        for source, destination in reversed(completed):
            try:
                if os.path.lexists(source):
                    raise FileExistsError(source)
                os.rename(destination, source)
            except OSError:
                logging.exception('发票移动回滚失败，请核对 %s', source)
                failed = True
        if failed:
            raise InvoiceRollbackError('文件回滚失败，请联系管理员核对后再操作')
        raise


def _save_invoice_edits(meta, edits):
    """Plan every destination before moving files, including same-name collisions."""
    moves, paths = [], {}
    reserved = set()
    for inv_id, updated, move in edits:
        destination = inv_id
        if move:
            directory = f"{updated['month']}/{updated['status']}"
            if os.path.dirname(inv_id).replace('\\', '/') != directory:
                filename = os.path.basename(inv_id)
                stem, ext = os.path.splitext(filename)
                counter = 0
                while True:
                    destination = f'{directory}/{filename}'
                    target = _active_pdf_path(destination)
                    if not target:
                        return None, (jsonify(success=False, error='发票目录无效'), 400)
                    if not os.path.lexists(target) and os.path.normcase(target) not in reserved and destination not in meta:
                        break
                    counter += 1
                    filename = f'{stem}_{counter}{ext}'
                reserved.add(os.path.normcase(target))
                moves.append((_active_pdf_path(inv_id), target))
                paths[inv_id] = destination
                meta.pop(inv_id, None)
        updated.update(rel_path=destination, filename=os.path.basename(destination))
        meta[destination] = updated
    try:
        _commit_invoice_moves(meta, moves)
    except (OSError, RuntimeError) as exc:
        logging.warning('发票保存失败: %s', exc)
        message = str(exc) if isinstance(exc, InvoiceRollbackError) else '发票保存失败，请稍后重试'
        return None, (jsonify(success=False, error=message), 503)
    for old, new in paths.items():
        _migrate_cache_key(old, new)
    return paths, None


def organize_all_files():
    return _organize_impl()


def _safe_name(s):
    """文件名字符安全化"""
    if not s: return '未知'
    return re.sub(r'[\\/:*?"<>|]', '_', str(s))


# ---- 生成标准文件名（供整理/入库复用）----
def _generate_standard_name(filepath, confirmed_amount=None, *, confirmed_date=None,
                            confirmed_vendor=None, confirmed_category=None):
    """根据PDF内容和文件名生成标准化名称: {category}-{amount}元-{vendor}-{inv_num}-{date}-发票.pdf"""
    info = extract_invoice_info(filepath)
    fn_info = parse_invoice_filename(os.path.basename(filepath))

    # 金额：优先文件名，其次PDF内容
    amount = Decimal('0.00')
    if fn_info and fn_info.get('from_filename') and fn_info.get('amount'):
        amount = fn_info['amount']
    if not amount and info.get('amount'):
        amount = info['amount']

    if confirmed_amount is not None:
        amount = confirmed_amount

    # 日期
    date_str = ''
    if fn_info and fn_info.get('date'):
        date_str = fn_info['date'].replace('-', '.')
    if not date_str and info.get('date'):
        date_str = info['date'].replace('-', '.')
    if not date_str:
        # 从文件名尝试提取
        m = re.search(r'(\d{4}\.\d{2}\.\d{2})', os.path.basename(filepath))
        if m: date_str = m.group(1)
    if confirmed_date is not None:
        date_str = confirmed_date.replace('-', '.')

    # 供应商
    vendor = (fn_info or {}).get('vendor', '') if fn_info else ''
    if not vendor or vendor == os.path.basename(filepath)[:-4] or '销名称' in vendor or '销 名称' in vendor:
        vendor = info.get('vendor', '')
    vendor = _safe_name(vendor if confirmed_vendor is None else confirmed_vendor)

    # 类别
    category = (fn_info or {}).get('category', '') if fn_info else ''
    if confirmed_category is not None:
        category = confirmed_category
    if not category: category = '其他'
    category = _safe_name(category)

    # 发票号码
    inv_num = info.get('invoice_number', '')
    inv_num_safe = _safe_name(inv_num)[:16] if inv_num else ''

    # 组装
    parts = []
    if category: parts.append(category)
    if amount > 0 or confirmed_amount is not None: parts.append(f'{amount:.2f}元')
    if vendor: parts.append(vendor)
    if inv_num_safe: parts.append(inv_num_safe)
    if date_str: parts.append(date_str)
    parts.append('发票.pdf')
    return '-'.join(parts)


def _do_move(results, meta, inv_id, old_path, new_path, month, status):
    inv_id = os.path.relpath(old_path, BASE_DIR).replace('\\', '/')
    existing = meta.get(inv_id, {})
    # 尝试生成标准化文件名
    try:
        cents = existing.get('confirmed_amount_cents')
        std_name = _generate_standard_name(
            old_path, Decimal(format_cents(cents)) if cents is not None else None,
            confirmed_date=existing.get('confirmed_date'),
            confirmed_vendor=existing.get('confirmed_vendor'),
            confirmed_category=existing.get('category_override'))
    except:
        std_name = os.path.basename(new_path)
    target_dir = os.path.dirname(new_path)
    new_path = os.path.join(target_dir, std_name)

    counter = 1
    orig = new_path
    while os.path.exists(new_path):
        name, ext = os.path.splitext(os.path.basename(orig))
        new_path = os.path.join(os.path.dirname(orig), f"{name}_{counter}{ext}")
        counter += 1

    inv_num = ''
    try:
        inv_num = extract_invoice_info(old_path).get('invoice_number', '')
    except Exception:
        pass

    try:
        if os.path.isfile(old_path):
            _snapshot_before_mutation(old_path, new_path)
            shutil.move(old_path, new_path)
            results['moved'] += 1
            old_rel = os.path.relpath(old_path, BASE_DIR).replace('\\', '/')
            new_rel = os.path.relpath(new_path, BASE_DIR).replace('\\', '/')
            old_meta = meta.pop(inv_id, {})
            old_meta.update({
                'rel_path': new_rel, 'month': month,
                'filename': os.path.basename(new_path),
                'status': status if not old_meta.get('status') else old_meta['status'],
                'invoice_number': old_meta.get('invoice_number') or inv_num,
                'organized': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            })
            meta[new_rel] = old_meta
            _migrate_cache_key(old_rel, new_rel)
        else:
            results['errors'] += 1
            results['details'].append(f'文件不存在: {old_path}')
    except PermissionError as e:
        results['errors'] += 1
        results['details'].append(f'权限不足: {old_path} ({e})')
    except Exception as e:
        results['errors'] += 1
        results['details'].append(f'{os.path.basename(old_path)}: {e}')


# ===================== 查重 =====================

def _build_invoice_number_index():
    """建立发票号码索引"""
    index = {}
    for entry in os.listdir(BASE_DIR):
        entry_path = os.path.join(BASE_DIR, entry)
        if not os.path.isdir(entry_path) or is_skipped(entry): continue
        for root, dirs, files in os.walk(entry_path):
            dirs[:] = [d for d in dirs if not is_skipped(d)]
            for f in files:
                if not f.lower().endswith('.pdf'): continue
                fp = os.path.join(root, f)
                inv_num = extract_invoice_number(fp)
                if inv_num:
                    if inv_num not in index:
                        index[inv_num] = []
                    index[inv_num].append(os.path.relpath(fp, BASE_DIR))
    return index


def _existing_file_hashes():
    """一次性哈希已入库发票，供批量查重复用（逐张重算会退化为 O(N²) 读盘）。"""
    hashes = {}
    for key, entry in load_meta().items():
        path = os.path.join(BASE_DIR, entry.get('rel_path', key))
        if os.path.isfile(path):
            digest = _file_hash(path)
            if digest:
                hashes[os.path.normcase(os.path.abspath(path))] = digest
    return hashes


_DEDUPE_CACHE = {'signature': None, 'index': {}, 'hashes': {}}


def _invoice_tree_signature():
    """廉价指纹：元数据文件的 mtime/size 加 PDF 相对路径集合。

    任何上传、移动或整理都会改写元数据，因此签名随之变化；只有原地覆盖文件
    这种不经过应用的改动不会被发现（正常流程不会发生）。
    """
    try:
        stat = os.stat(META_FILE)
        meta_part = (int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        meta_part = (0, 0)
    paths = []
    for entry in os.listdir(BASE_DIR):
        entry_path = os.path.join(BASE_DIR, entry)
        if not os.path.isdir(entry_path) or is_skipped(entry):
            continue
        for root, dirs, files in os.walk(entry_path):
            dirs[:] = [d for d in dirs if not is_skipped(d)]
            for name in files:
                if name.lower().endswith('.pdf'):
                    paths.append(os.path.relpath(os.path.join(root, name), BASE_DIR))
    return (meta_part, tuple(sorted(paths)))


def invoice_dedupe_indexes():
    """单张上传复用查重索引：命中缓存时不再逐张解析全库 PDF、重算全部 MD5。"""
    signature = _invoice_tree_signature()
    if _DEDUPE_CACHE['signature'] != signature:
        _DEDUPE_CACHE['index'] = _build_invoice_number_index()
        _DEDUPE_CACHE['hashes'] = _existing_file_hashes()
        _DEDUPE_CACHE['signature'] = signature
    return _DEDUPE_CACHE['index'], _DEDUPE_CACHE['hashes']


# ---- 查重：按发票号索引 + 文件内容 MD5 双重校验 ----
def check_duplicates(rel_path, index=None, hashes=None):
    """检查单个文件是否与已有文件重复；可传入预建索引供批量复用。"""
    fp = os.path.join(BASE_DIR, rel_path)
    if not os.path.isfile(fp): return None

    inv_num = extract_invoice_number(fp)
    candidates = []

    # 1. 按发票号码查重
    if inv_num:
        index = _build_invoice_number_index() if index is None else index
        existing = index.get(inv_num, [])
        for ep in existing:
            if os.path.normcase(ep) != os.path.normcase(rel_path):
                candidates.append({'type': '发票号码相同', 'path': ep})

    # 2. 按文件内容 MD5 查重
    fp_hash = _file_hash(fp)
    if fp_hash:
        if hashes is None:
            hashes = _existing_file_hashes()
        target = os.path.normcase(os.path.abspath(fp))
        for existing_path, digest in hashes.items():
            if existing_path != target and digest == fp_hash:
                candidates.append({'type': '文件内容完全相同',
                                   'path': os.path.relpath(existing_path, BASE_DIR).replace('\\', '/')})

    return candidates if candidates else None


def duplicate_guard(data, rel_path, index=None, hashes=None):
    """Server-side duplicate gate; only finance may accept a known duplicate.

    Returns an error response (or None when the caller may continue). The
    client-supplied "skip" flag was removed on purpose: any member could bypass
    duplicate detection by sending it.
    """
    allow = data.get('allow_duplicate', False)
    if type(allow) is not bool:
        return jsonify(success=False, error='allow_duplicate 必须是布尔值'), 400
    if index is None or hashes is None:
        cached_index, cached_hashes = invoice_dedupe_indexes()
        index = cached_index if index is None else index
        hashes = cached_hashes if hashes is None else hashes
    duplicates = check_duplicates(rel_path, index=index, hashes=hashes) or []
    if not duplicates:
        return None
    if not allow:
        return jsonify({
            'success': False, 'error': '存在重复发票',
            'duplicates': _visible_duplicates(duplicates), 'code': 'DUPLICATE',
        }), 200
    if not _is_finance():
        return jsonify({'success': False, 'error': '只有财务可以确认重复发票入库'}), 403
    return None


# ===================== 发票扫描 =====================

# ---- 全量扫描：遍历文件夹并合并元数据 → 发票列表（元数据键做了反斜杠→正斜杠归一化）----
def scan_invoices(use_cache=True, persist_cache=True):
    meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}
    # 一次扫描只读写金额缓存一份：逐张 load/save 会把列表接口拖成 O(N²) I/O。
    cache = {k.replace('\\', '/'): v for k, v in load_cache().items()} if use_cache else {}
    cache_dirty = False
    invoices = []

    for entry in os.listdir(BASE_DIR):
        entry_path = os.path.join(BASE_DIR, entry)
        if not os.path.isdir(entry_path) or is_skipped(entry): continue

        if MONTH_PATTERN.match(entry):
            month = entry
            for status in STATUS_NAMES:
                status_dir = os.path.join(entry_path, status)
                if not os.path.isdir(status_dir): continue
                for f in os.listdir(status_dir):
                    if not f.lower().endswith('.pdf'): continue
                    cache_dirty |= bool(_add_invoice(invoices, meta, month, status, os.path.join(status_dir, f), use_cache, cache))
            for f in os.listdir(entry_path):
                fp = os.path.join(entry_path, f)
                if os.path.isfile(fp) and f.lower().endswith('.pdf'):
                    cache_dirty |= bool(_add_invoice(invoices, meta, month, '未报销', fp, use_cache, cache))
        else:
            for root, dirs, files in os.walk(entry_path):
                dirs[:] = [d for d in dirs if not is_skipped(d)]
                for f in files:
                    if not f.lower().endswith('.pdf'): continue
                    folder_hint = '已报' in entry
                    found_status = None
                    for mid, mdata in meta.items():
                        if mdata.get('filename') == f:
                            found_status = mdata.get('status'); break
                    if not found_status or found_status not in STATUS_NAMES:
                        found_status = '已报销' if folder_hint else '未报销'
                    m = re.match(r'^(\d{4}\.\d{1,2})', entry)
                    month = _normalize_month(m.group(1)) if m else entry
                    cache_dirty |= bool(_add_invoice(invoices, meta, month, found_status, os.path.join(root, f), use_cache, cache))

    if use_cache and cache_dirty and persist_cache:
        save_cache(cache)

    seen = set()
    unique = []
    for inv in invoices:
        key = os.path.normcase(inv['rel_path'])
        if key not in seen:
            seen.add(key)
            unique.append(inv)
    unique.sort(key=lambda x: x['id'])
    if has_request_context():
        names = {row['id']: row['name'] for row in get_db().execute('SELECT id,name FROM members')}
        for invoice in unique:
            owner_id = invoice.get('submitter_id')
            if owner_id in names:
                invoice['submitter_original'] = invoice['submitter']
                invoice['submitter'] = names[owner_id]
    return unique


def _begin_invoice_snapshot():
    """Called only under the cross-process writer lock, before any file changes."""
    previous = load_json(SNAPSHOT_FILE)
    save_json(SNAPSHOT_STATE_FILE, {'state': 'updating', 'generation': previous.get('generation')})


def _fail_invoice_snapshot():
    try:
        previous = load_json(SNAPSHOT_FILE)
        save_json(SNAPSHOT_STATE_FILE, {'state': 'failed', 'generation': previous.get('generation')})
    except (OSError, RuntimeError):
        logging.error('无法保存发票快照失败状态，请检查发票目录权限和磁盘空间')


def _snapshot_identity(entry):
    key = entry.get('personal_invoice_key')
    if key:
        return hashlib.sha256(key.encode()).hexdigest()
    return None


def _publish_invoice_snapshot(records=None):
    """Publish a complete scan atomically; failed scans retain the last snapshot.

    These records contain only scan results. Permissions and ownership are
    checked again on every read, never trusted from this persisted cache.
    """
    try:
        records = scan_invoices(persist_cache=False) if records is None else records
        meta = load_meta()
        identities = {}
        for item in records:
            item['amount'] = str(item['amount'])
            identity = _snapshot_identity(meta.get(item['id'], {}))
            if identity:
                identities[item['id']] = identity
        generation = uuid.uuid4().hex
        save_json(SNAPSHOT_FILE, {'records': records, 'identities': identities, 'generation': generation,
                                 'updated_at': datetime.now().astimezone().isoformat(timespec='seconds')})
        save_json(SNAPSHOT_STATE_FILE, {'state': 'current', 'generation': generation})
        return True
    except (OSError, RuntimeError, ValueError) as exc:
        logging.warning('发票快照更新失败，继续提供上次完成结果: %s', exc)
        _fail_invoice_snapshot()
        return False


def _read_invoice_snapshot(user, *, include_personal_key=False, internal_review=False):
    """Never scans PDFs or writes cache files on the read path."""
    snapshot = load_json(SNAPSHOT_FILE)
    meta = {key.replace('\\', '/'): value for key, value in load_meta().items()}
    # Check publication last, so a path replaced between these reads is detected.
    publication = load_json(SNAPSHOT_STATE_FILE)
    state = publication.get('state', 'updating')
    stale = state != 'current' or snapshot.get('generation') != publication.get('generation')
    g.invoice_snapshot_state = state
    g.invoice_snapshot_generation = snapshot.get('generation')
    g.invoice_snapshot_updated_at = snapshot.get('updated_at', '')
    if 'records' not in snapshot:
        return None
    finance = _is_finance(user)
    if finance and request.endpoint == 'invoices.api_invoices' and not _personal_view():
        g.invoice_page_meta = meta
    names = {row['id']: row['name'] for row in get_db().execute('SELECT id,name FROM members')}
    result = []
    identities = snapshot.get('identities', {})
    for original in snapshot['records']:
        item = dict(original)
        owner = meta.get(item['id'], {})
        # A removed PDF's path can be reused before a new snapshot is published.
        # Never combine the old invoice's fields with the replacement's owner.
        # Legacy invoices may receive their first key when a user opens a claim.
        if stale and identities.get(item['id']) != _snapshot_identity(owner):
            continue
        if not owner and state != 'current' and not os.path.isfile(_active_pdf_path(item['id']) or ''):
            continue
        if not internal_review and not finance and not _belongs_to_user(owner, user):
            continue
        item['submitter_id'] = owner.get('submitter_id')
        item['ownership_unresolved'] = not bool(item['submitter_id'])
        item['submitter_original'] = owner.get('submitter', item.get('submitter', ''))
        item['submitter'] = names.get(item['submitter_id'], item['submitter_original'])
        item['amount'] = decimal_amount(item['amount'])
        if owner.get('amount_corrected'):
            item.update(money_fields(owner['confirmed_amount_cents']), source='人工修正')
            item['amount'] = Decimal(item['amount'])
        if include_personal_key:
            item['personal_invoice_key'] = owner.get('personal_invoice_key')
        result.append(item)
    return result


@contextmanager
def personal_invoice_catalog(user, *, internal_review=False):
    """Read a completed catalog while holding the lock shared with invoice moves."""
    start_invoice_worker()
    if not _invoice_lock.acquire(timeout=5):
        raise TimeoutError('发票正在处理中')
    try:
        records = _read_invoice_snapshot(user, include_personal_key=True, internal_review=internal_review)
        if records is None or g.invoice_snapshot_state != 'current' or not g.invoice_snapshot_generation:
            raise RuntimeError('发票目录尚未更新完成')
        # A legacy invoice needs a persistent identity before a draft can refer
        # to it. This writes metadata under the invoice lock without allocating
        # anything to a reimbursement.
        legacy = [item for item in records if item['submitter_id'] and not item['personal_invoice_key']]
        if legacy:
            keys = ensure_personal_invoice_keys([item['id'] for item in legacy])
            if keys is None:
                raise RuntimeError('发票目录已变化，请重新加载')
            for item, key in zip(legacy, keys):
                item['personal_invoice_key'] = key
        yield g.invoice_snapshot_generation, records
    finally:
        _invoice_lock.release()


def invoice_selection_id(invoice):
    """Opaque applicant-side reference. Never store an invoice's filename in a draft."""
    message = f"invoice-selection\0{invoice['submitter_id']}\0{invoice['personal_invoice_key']}".encode()
    return hmac.digest(current_app.secret_key.encode(), message, 'sha256').hex()


def ensure_personal_invoice_keys(invoice_ids):
    """Store identities that follow these files when normal invoice operations move them."""
    meta = load_meta()
    keys = []
    changed = False
    for invoice_id in invoice_ids:
        path = _safe_join(invoice_id) if _is_safe_rel(invoice_id) else None
        invoice = meta.get(invoice_id)
        if invoice is None or not path or not os.path.isfile(path):
            return None
        key = invoice.get('personal_invoice_key')
        if not key:
            key = invoice['personal_invoice_key'] = uuid.uuid4().hex
            changed = True
        keys.append(key)
    if changed:
        save_meta(meta)
    return keys


def _personal_view():
    return request.args.get('scope') == 'mine'


def _scoped_invoice_records(user):
    records = g.invoice_snapshot_records
    if not _personal_view():
        return records
    from modules.funds import personal_invoice_payments, personal_invoice_progress

    mine = [invoice for invoice in records if _belongs_to_user(invoice, user)]
    payments = personal_invoice_payments() if any(row['personal_invoice_key'] for row in mine) else {}
    progress = personal_invoice_progress() if payments or any(row['personal_invoice_key'] for row in mine) else {}
    for invoice in mine:
        key = invoice.pop('personal_invoice_key')
        invoice['archive_status'] = invoice['status']
        invoice['personal_progress'] = progress.get(key, '')
        owner_id, paid_at = payments.get(key, (None, None))
        paid = owner_id == user['id'] and bool(paid_at)
        invoice['status'] = PERSONAL_STATUS_NAMES[paid]
        invoice['reimbursed_date'] = ''
    return mine


# ---- 单文件 → 发票字典（合并元数据字段，ID 使用正斜杠相对路径）----
def _add_invoice(invoices, meta, month, status, filepath, use_cache=True, cache=None):
    """追加一张发票并返回是否向金额缓存写入新条目。"""
    filename = os.path.basename(filepath)
    rel_path = os.path.relpath(filepath, BASE_DIR).replace('\\', '/')
    inv_id = rel_path
    info = parse_invoice_filename(filename)
    if info is None: return
    inv_meta = meta.get(inv_id, {})
    final_status = inv_meta.get('status', status)
    if final_status not in STATUS_NAMES: final_status = status

    inv = {
        'id': inv_id, 'month': inv_meta.get('month', month),
        'folder': os.path.dirname(rel_path), 'rel_path': rel_path, 'filename': filename,
        'category': inv_meta.get('category_override') or info['category'],
        'amount': info['amount'], 'vendor': inv_meta.get('confirmed_vendor', info['vendor']),
        'date': inv_meta.get('confirmed_date', inv_meta.get('date', info['date'])),
        'seq': info['seq'], 'status': final_status,
        'submitter': inv_meta.get('submitter', ''), 'submitter_id': inv_meta.get('submitter_id'),
        'ownership_unresolved': not bool(inv_meta.get('submitter_id')),
        'notes': inv_meta.get('notes', ''),
        'from_filename': info['from_filename'], 'source': '',
        'reimbursed_date': inv_meta.get('reimbursed_date', ''),
        'tags': inv_meta.get('tags', []),
        'invoice_number': inv_meta.get('invoice_number', ''),
    }
    confirmed = inv_meta.get('confirmed_amount_cents')
    if confirmed is not None:
        if type(confirmed) is not int or not 0 <= confirmed <= MAX_CENTS:
            raise RuntimeError(f'发票确认金额分值无效：{inv_id}')
        inv['amount'] = Decimal(format_cents(confirmed))
        inv['source'] = '人工修正' if inv_meta.get('amount_corrected') else '人工确认'
        cache_dirty = False
    else:
        inv['amount'], inv['source'], cache_dirty = resolve_amount(
            inv, use_cache=use_cache, cache=cache)
    inv['amount_cents'] = str(to_cents(inv['amount']))
    invoices.append(inv)
    return cache_dirty



# 由服务端对完整结果集排序，再分页，不能仅对当前页做浏览器排序。
# 日期/月份采用实际日历值；金额使用整数分，避免字符串字典序与浮点误差。
INVOICE_SORT_FIELDS = frozenset({
    'date', 'month', 'amount', 'status', 'submitter',
    'category', 'vendor', 'invoice_number', 'filename',
})
_INVOICE_DATE_RE = re.compile(
    r'^\s*(\d{4})\s*[-./年]\s*(\d{1,2})\s*[-./月]\s*(\d{1,2})\s*日?\s*$'
)
_INVOICE_MONTH_RE = re.compile(r'^\s*(\d{4})\s*[./-]\s*(\d{1,2})\s*$')


def _invoice_date_value(value):
    if not isinstance(value, str):
        return None
    match = _INVOICE_DATE_RE.fullmatch(value)
    if not match:
        return None
    try:
        return datetime(*(int(part) for part in match.groups())).toordinal()
    except ValueError:
        return None


def _invoice_month_value(value):
    if not isinstance(value, str):
        return None
    match = _INVOICE_MONTH_RE.fullmatch(value)
    if not match:
        return None
    year, month = (int(part) for part in match.groups())
    return year * 12 + month if 1 <= year <= 9999 and 1 <= month <= 12 else None


def _invoice_sort_value(invoice, field):
    value = invoice.get(field)
    if value is None or value == '':
        return None
    if field == 'date':
        return _invoice_date_value(value)
    if field == 'month':
        return _invoice_month_value(value)
    if field == 'amount':
        return to_cents(value)
    if field == 'status':
        statuses = STATUS_NAMES + PERSONAL_STATUS_NAMES
        return statuses.index(value) if value in statuses else None
    text = str(value).strip()
    if not text:
        return None
    # 自然排序：供应商2在供应商10之前，发票号中的数字按数值比较。
    return tuple((1, int(part)) if part.isascii() and part.isdigit()
                 else (0, part.casefold())
                 for part in re.split(r'([0-9]+)', text) if part)


def sort_invoices(invoices, sort_by='date', sort_order='desc'):
    """字段白名单；稳定的 ID 次序；无效/缺失字段始终放在末尾。"""
    if sort_by not in INVOICE_SORT_FIELDS or sort_order not in ('asc', 'desc'):
        raise ValueError('无效的发票排序参数')
    ordered = sorted(invoices, key=lambda invoice: str(invoice.get('id', '')))
    decorated = [(invoice, _invoice_sort_value(invoice, sort_by)) for invoice in ordered]
    available = [pair for pair in decorated if pair[1] is not None]
    available.sort(key=lambda pair: pair[1], reverse=(sort_order == 'desc'))
    return [invoice for invoice, _ in available] + [
        invoice for invoice, value in decorated if value is None
    ]


# ===================== 统计 =====================

# ---- 统计聚合：总数/总额/状态/提交人/类别/月份 ----
def get_stats(invoices, statuses=STATUS_NAMES):
    total_cents = 0
    groups = {'status_stats': {status: {'count': 0, 'cents': 0} for status in statuses},
              'submitter_stats': {}, 'category_stats': {}, 'month_stats': {}}
    for invoice in invoices:
        cents = to_cents(invoice['amount'])
        total_cents += cents
        submitter = (f"{invoice['submitter']} (#{invoice['submitter_id']})" if invoice.get('submitter_id')
                     else (invoice['submitter'] + '（待确认）' if invoice['submitter'] else '未指定'))
        labels = {'status_stats': invoice['status'], 'submitter_stats': submitter,
                  'category_stats': invoice['category'] or '未分类', 'month_stats': invoice['month']}
        for group, label in labels.items():
            bucket = groups[group].setdefault(label, {'count': 0, 'cents': 0})
            bucket['count'] += 1
            bucket['cents'] += cents
    for group in groups.values():
        for bucket in group.values():
            bucket.update(money_fields(bucket.pop('cents')))
    groups['month_stats'] = dict(sorted(groups['month_stats'].items(), reverse=True))
    return {'total_count': len(invoices), **money_fields(total_cents, 'total_amount'), **groups}


# ===================== 路由 =====================

@bp.route('/')
def index():
    user = current_user()
    # Jinja tojson protects the user name inside the inline app config script.
    return render_template("invoices.html", me=user, page="invoices",
                           role_names=ROLE_NAMES, is_finance=_is_finance(user),
                           can_correct_invoices=can_correct_invoices(user))


# ==================== 列表 / 统计 / 提交人 ====================
@bp.route('/api/invoices')
# ---- 列表：成员仅返回自己的（服务端过滤 submitter）----
def api_invoices():
    result = _scoped_invoice_records(current_user())
    if request.args.get('ownership') == 'unresolved':
        result = [i for i in result if i['ownership_unresolved']]
    if request.args.get('submitter_id'):
        try:
            owner_id = int(request.args['submitter_id'])
            if not 0 <= owner_id <= 2**63 - 1:
                raise ValueError()
        except ValueError:
            return jsonify(error='提交人筛选参数无效'), 400
        result = [i for i in result if (i['submitter_id'] or 0) == owner_id]

    for key in ['month', 'category', 'status', 'submitter']:
        val = request.args.get(key, '').strip()
        if val: result = [i for i in result if i[key] == val]

    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    from_day = _invoice_date_value(date_from) if date_from else None
    to_day = _invoice_date_value(date_to) if date_to else None
    if (date_from and from_day is None) or (date_to and to_day is None):
        return jsonify(error='日期筛选参数无效'), 400
    if from_day is not None:
        result = [i for i in result if (day := _invoice_date_value(i.get('date'))) is not None
                  and day >= from_day]
    if to_day is not None:
        result = [i for i in result if (day := _invoice_date_value(i.get('date'))) is not None
                  and day <= to_day]

    search = request.args.get('search', '').lower()
    if search:
        result = [i for i in result if
                  search in i['vendor'].lower() or search in i['category'].lower() or
                  search in i['filename'].lower() or search in str(i['amount']) or
                  search in str(i.get('notes', '')).lower() or
                  search in str(i.get('submitter', '')).lower() or
                  search in str(i.get('invoice_number', '')).lower()]

    min_amt = request.args.get('min_amount', '')
    max_amt = request.args.get('max_amount', '')
    try:
        low = decimal_amount(min_amt) if min_amt else None
        high = decimal_amount(max_amt) if max_amt else None
        page = int(request.args.get('page', 1))
        per_page = int(request.args.get('per_page', 50))
        if page < 1 or per_page < 1 or per_page > 100:
            raise ValueError()
    except (TypeError, ValueError):
        return jsonify({'error': '筛选或分页参数无效'}), 400
    if low is not None: result = [i for i in result if i['amount'] >= low]
    if high is not None: result = [i for i in result if i['amount'] <= high]

    inv_id = request.args.get('id', '')
    if inv_id: result = [i for i in result if i['id'] == inv_id]
    sort_by = request.args.get('sort_by', 'date')
    sort_order = request.args.get('sort_order', 'desc').lower()
    try:
        result = sort_invoices(result, sort_by, sort_order)
    except ValueError:
        return jsonify(error='排序参数无效'), 400
    total = len(result)
    start = (page - 1) * per_page
    end = start + per_page
    rows = result[start:end]
    if rows and hasattr(g, 'invoice_page_meta'):
        meta = g.invoice_page_meta
        for row in rows:
            entry = meta.get(row['id'], {})
            row['revision'] = _invoice_revision(row['id'], entry)
            if inv_id:
                row['history'] = entry.get('correction_history', [])
                try:
                    row['allocated'] = bool(_allocated_invoice_keys([entry]))
                except sqlite3.Error:
                    row['allocated'] = None
    return jsonify({'data': rows, 'total': total, 'page': page, 'per_page': per_page})


@bp.route('/api/stats')
# ---- 统计：成员仅统计自己的 ----
def api_stats():
    return jsonify(get_stats(_scoped_invoice_records(current_user()),
                             PERSONAL_STATUS_NAMES if _personal_view() else STATUS_NAMES))


@bp.route('/api/submitters')
# ---- 提交人下拉：成员只返回自己（财务返回全部）----
def api_submitters():
    user = current_user()
    if not _is_finance(user) or _personal_view():
        return jsonify([user['name']])
    subs = set()
    for v in g.invoice_snapshot_records:
        s = v.get('submitter', '').strip()
        if s: subs.add(s)
    return jsonify(sorted(subs))


@bp.get('/api/owners')
@finance_required
def api_owners():
    return jsonify(members=[dict(row) for row in get_db().execute(
        'SELECT id,name,username,is_active,deleted_at FROM members ORDER BY name,id')])


def _invoice_revision(invoice_id, entry):
    # Hash canonical metadata, not a second-resolution timestamp. The private
    # reimbursement key is included in the hash but never sent to the browser.
    value = json.dumps([invoice_id, entry], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def _record_change(entry, action, **changes):
    actor = current_user()
    event = dict(action=action, actor_id=actor['id'], actor=actor['name'],
                 at=datetime.now().astimezone().isoformat(timespec='seconds'), **changes)
    entry['correction_history'] = [*entry.get('correction_history', []), event]


def _set_submitter(entry, name, member_id):
    previous = entry.get('submitter_id') or 0
    if previous != member_id or (not previous and name != entry.get('submitter', '')):
        _record_change(entry, 'submitter', before=previous, after=member_id,
                       before_name=entry.get('submitter', ''), after_name=name)
    entry.update(submitter=name, submitter_id=member_id, ownership_source='manual')


def _check_unallocated(entries):
    try:
        if _allocated_invoice_keys(entries):
            return jsonify(success=False, code='INVOICE_ALLOCATED',
                           error='已关联个人报销，请先解除关联。已付款的申请须先由财务纠错或撤销付款。'), 409
    except sqlite3.Error:
        return jsonify(success=False, error='无法核对报销关联，请稍后重试'), 503


def _stale_invoice():
    return jsonify(success=False, code='INVOICE_CHANGED', error='发票已更新，请刷新后重新核对'), 409


def _correction_target(data, meta):
    """Read the current invoice under the same lock used to allocate reimbursements."""
    key = data.get('id')
    path = _active_pdf_path(key)
    if not path:
        return None, (jsonify(success=False, error='无效发票 ID'), 400)
    if not os.path.isfile(path):
        return None, (jsonify(success=False, error='发票已移动或不存在'), 404)
    key = key.replace('\\', '/')
    entry = meta.get(key, {})
    if data.get('revision') != _invoice_revision(key, entry):
        return None, _stale_invoice()
    if error := _check_unallocated([entry]):
        return None, error
    rows = []
    parts = key.split('/')
    fallback = '已报销' if '已报' in parts[0] else '未报销'
    status = parts[1] if len(parts) > 2 and parts[1] in STATUS_NAMES else fallback
    _add_invoice(rows, meta, parts[0], status, path, cache=load_cache())
    if not rows or rows[0]['id'] != key:
        return None, _stale_invoice()
    owner = get_db().execute('SELECT name FROM members WHERE id=?', (entry.get('submitter_id'),)).fetchone()
    if owner:
        rows[0]['submitter'] = owner['name']
    return rows[0], None


@bp.post('/api/invoice/correct-amount')
@corrector_required
def api_correct_amount():
    data = money_json()
    try:
        cents = to_cents(data.get('amount'), positive=True)
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400
    try:
        meta = load_meta()
        invoice, error = _correction_target(data, meta)
        if error:
            return error
        key = invoice['id']
        if int(invoice['amount_cents']) != cents:
            entry = meta.setdefault(key, {})
            _record_change(entry, 'amount', before=format_cents(int(invoice['amount_cents'])),
                           after=format_cents(cents))
            entry.update(confirmed_amount_cents=cents, amount_corrected=True,
                         updated=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            save_meta(meta)
            g.audit_details.update(before_cents=invoice['amount_cents'], after_cents=str(cents))
        return jsonify(success=True, id=key, **money_fields(cents))
    except (OSError, RuntimeError) as exc:
        logging.warning('发票金额修正未完成: %s', exc)
        return jsonify(success=False, error='金额修正失败，请检查文件后重试'), 503


def _forget_cached_amount(key):
    try:
        cache = load_cache()
        if cache.pop(key, None) is not None:
            save_cache(cache)
    except (OSError, RuntimeError, ValueError) as exc:
        logging.warning('已移入回收站，清理金额缓存失败: %s', exc)


def _trash_failure(exc):
    logging.warning('发票回收站操作失败: %s', exc)
    message = str(exc) if isinstance(exc, InvoiceRollbackError) else '回收站操作失败，请稍后重试或联系管理员核对文件'
    return jsonify(success=False, error=message), 503


@bp.post('/api/invoice/trash')
@corrector_required
def api_invoice_trash():
    data = request.get_json(silent=True) or {}
    reason = data.get('reason')
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        return jsonify(success=False, error='请填写删除原因，最多 500 字'), 400
    try:
        meta = load_meta()
        invoice, error = _correction_target(data, meta)
        if error:
            return error
        key = invoice['id']
        entry = meta.pop(key, {})
        token = uuid.uuid4().hex
        _record_change(entry, 'trash', reason=reason.strip(), trash_id=token)
        summary = invoice_trash.summary(invoice, entry['correction_history'][-1])
        ensure_dir(invoice_trash.path(BASE_DIR))
        original = _active_pdf_path(key)
        if not original:
            return _stale_invoice()
        pdf = invoice_trash.path(BASE_DIR, token + '.pdf')
        info = invoice_trash.path(BASE_DIR, token + '.json')
        # Persist recovery information first. Keep the manifest if compensation fails.
        save_json(info, dict(original=key, entry=entry, summary=summary, sha256=invoice_trash.digest(original)))
        try:
            _commit_invoice_moves(meta, [(original, pdf)])
        finally:
            if not os.path.lexists(pdf):
                invoice_trash.discard_manifest(info)
        _forget_cached_amount(key)
        g.audit_details.update(trash_id=token, submitter_id=invoice['submitter_id'])
        return jsonify(success=True, trash_id=token)
    except (OSError, RuntimeError, ValueError) as exc:
        return _trash_failure(exc)


def _trash_record(token):
    record = load_json(invoice_trash.path(BASE_DIR, token + '.json'))
    if (not isinstance(record, dict) or not isinstance(record.get('entry'), dict)
            or not isinstance(record.get('summary'), dict) or record['summary'].get('trash_id') != token
            or not _active_pdf_path(record.get('original'))):
        raise RuntimeError('回收站记录不完整，请核对备份')
    return record


@bp.get('/api/trash')
@corrector_required
def api_invoice_trash_list():
    try:
        page = int(request.args.get('page', 1))
        if page < 1:
            raise ValueError()
    except ValueError:
        return jsonify(success=False, error='页码无效'), 400
    try:
        tokens = invoice_trash.list_tokens(BASE_DIR)
        per_page = 25
        start = (page - 1) * per_page
        rows = [_trash_record(token)['summary'] for token in tokens[start:start + per_page]]
        return jsonify(success=True, data=rows, total=len(tokens), page=page, per_page=per_page)
    except (OSError, RuntimeError, ValueError) as exc:
        return _trash_failure(exc)


def _restore_conflict(record, meta, pdf):
    key = record['original']
    if key in meta or os.path.lexists(_active_pdf_path(key)):
        return '原文件位置已被占用，请先核对现有发票'
    if invoice_trash.digest(pdf) != record.get('sha256'):
        return '原件校验失败，请核对备份'
    numbers = {str(record['summary'].get('invoice_number') or '').strip(), extract_invoice_number(pdf)} - {None, ''}
    index, hashes = invoice_dedupe_indexes()
    if numbers.intersection(index) or any(
            str(entry.get('invoice_number') or '').strip() in numbers for entry in meta.values()):
        return '已有相同发票号码，请先核对，未恢复'
    digest = _file_hash(pdf)
    if digest and digest in hashes.values():
        return '已有相同文件，请先核对，未恢复'
    # The regular hash cache omits legacy files without metadata.
    for path in _invoice_tree_signature()[1]:
        active = os.path.join(BASE_DIR, path)
        if (not digest or os.path.normcase(os.path.abspath(active)) not in hashes) and \
                invoice_trash.digest(active) == record['sha256']:
            return '已有相同文件，请先核对，未恢复'
    return None


@bp.post('/api/invoice/restore')
@corrector_required
def api_invoice_restore():
    token = (request.get_json(silent=True) or {}).get('trash_id')
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token):
        return jsonify(success=False, error='回收站编号无效'), 400
    try:
        pdf = invoice_trash.path(BASE_DIR, token + '.pdf')
        if not os.path.isfile(pdf):
            return jsonify(success=False, error='回收站中没有该发票，请刷新核对'), 404
        record = _trash_record(token)
        entry = record['entry']
        if error := _check_unallocated([entry]):
            return error
        meta = load_meta()
        if conflict := _restore_conflict(record, meta, pdf):
            return jsonify(success=False, code='RESTORE_CONFLICT', error=conflict), 409
        key = record['original']
        _record_change(entry, 'restore', trash_id=token)
        entry.update(rel_path=key, filename=os.path.basename(key), updated=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        meta[key] = entry
        _commit_invoice_moves(meta, [(pdf, _active_pdf_path(key))])
        # Legacy PDF extraction is a cache hint, never a manual confirmation.
        if record['summary'].get('source') in ('PDF', 'PDF(缓存)'):
            try:
                cache = load_cache()
                cache[key] = {'amount_cents': int(record['summary']['amount_cents'])}
                save_cache(cache)
            except (OSError, RuntimeError, ValueError) as exc:
                logging.warning('发票已恢复，金额缓存写入失败，将重新解析 PDF: %s', exc)
        invoice_trash.discard_manifest(invoice_trash.path(BASE_DIR, token + '.json'))
        g.audit_details.update(trash_id=token, id=key, submitter_id=entry.get('submitter_id'))
        return jsonify(success=True, id=key)
    except (OSError, RuntimeError, ValueError) as exc:
        return _trash_failure(exc)


@bp.route('/api/invoice/update', methods=['POST'])
@finance_required
# ---- 修改发票：支持人工校正月份/开票日期，同时保证文件路径和元数据同步 ----
def api_invoice_update():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(success=False, error='参数格式无效'), 400
    if error := validate_fields(data):
        return jsonify(success=False, error=error), 400
    inv_id = data.get('id', '')
    if not _active_pdf_path(inv_id):
        return jsonify(success=False, error='无效发票 ID'), 400
    if {'amount', 'amount_cents', 'confirmed_amount_cents'} & data.keys():
        return jsonify(success=False, error='请使用专用的金额修正入口'), 400
    inv_id = inv_id.replace('\\', '/')
    source = _safe_join(inv_id)
    if not source or not os.path.isfile(source):
        return jsonify(success=False, error='发票文件不存在'), 404

    meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}
    existing = meta.get(inv_id, {})
    if 'revision' in data and data['revision'] != _invoice_revision(inv_id, existing):
        return _stale_invoice()
    parts = inv_id.split('/')
    old_month = existing.get('month') or parts[0]
    old_status = existing.get('status')
    if old_status not in STATUS_NAMES:
        old_status = parts[1] if len(parts) > 2 and parts[1] in STATUS_NAMES else '未报销'
    new_status = data.get('status', old_status)
    if new_status not in STATUS_NAMES:
        return jsonify(success=False, error='无效报销状态'), 400

    try:
        new_month = _validated_invoice_month(data['month']) if 'month' in data else old_month
        corrected_date = _validated_invoice_date(data['date']) if 'date' in data else None
        owner = (_resolve_submitter(data, existing)
                 if 'submitter_id' in data or 'submitter' in data else None)
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400

    if owner is not None and owner[1] != existing.get('submitter_id'):
        if error := _check_unallocated([existing]):
            return error
    updated = dict(existing)
    if owner is not None:
        _set_submitter(updated, *owner)
    for field in ('notes', 'category_override', 'reimbursed_date', 'tags', 'invoice_number'):
        if field in data:
            updated[field] = data[field]
    if corrected_date is not None:
        updated['date'] = corrected_date
        # Keep both metadata representations in sync after an explicit correction.
        updated['confirmed_date'] = corrected_date
    updated['month'] = new_month
    updated['status'] = new_status
    updated['updated'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    paths, error = _save_invoice_edits(meta, [(inv_id, updated, 'month' in data or 'status' in data)])
    if error:
        return error
    new_rel = paths.get(inv_id, inv_id)
    return jsonify(success=True, moved=bool(paths), id=new_rel, rel_path=new_rel)


@bp.route('/api/invoice/batch', methods=['POST'])
@finance_required
# ---- 批量修改发票（管理）----
def api_invoice_batch():
    data = request.get_json(force=True)
    ids = data.get('ids', [])
    updates = data.get('updates', {})
    allowed = {'status', 'submitter', 'submitter_id', 'notes', 'category_override',
               'reimbursed_date', 'tags', 'invoice_number'}
    if not isinstance(ids, list) or not isinstance(updates, dict) or not ids or len(ids) > 500:
        return jsonify({'success': False, 'error': '批量参数格式无效'}), 400
    if not updates or set(updates) - allowed:
        return jsonify({'success': False, 'error': '存在不允许修改的字段'}), 400
    if error := validate_fields(updates):
        return jsonify(success=False, error=error), 400
    if 'status' in updates and updates['status'] not in STATUS_NAMES:
        return jsonify({'success': False, 'error': '无效报销状态'}), 400
    if 'submitter' in updates or 'submitter_id' in updates:
        try:
            name, owner_id = _resolve_submitter(updates)
        except ValueError as exc:
            return jsonify(success=False, error=str(exc)), 400
        updates.update(submitter=name, submitter_id=owner_id)

    if any(not _active_pdf_path(key) for key in ids):
        return jsonify(success=False, error='无效发票 ID'), 400
    ids = [key.replace('\\', '/') for key in ids]
    versions = data.get('revisions')
    if len(set(ids)) != len(ids) or (versions is not None and not isinstance(versions, dict)):
        return jsonify(success=False, error='发票列表或版本无效'), 400
    meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}
    for key in ids:
        if not os.path.isfile(_active_pdf_path(key)):
            return _stale_invoice()
        if versions is not None and versions.get(key) != _invoice_revision(key, meta.get(key, {})):
            return _stale_invoice()
    if 'submitter_id' in updates:
        changed = [meta.get(key, {}) for key in ids if meta.get(key, {}).get('submitter_id') != owner_id]
        if error := _check_unallocated(changed):
            return error
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    edits = []
    for key in ids:
        entry = dict(meta.get(key, {}))
        if 'submitter_id' in updates:
            _set_submitter(entry, name, owner_id)
        move = 'status' in updates and updates['status'] != entry.get('status')
        if move:
            entry.setdefault('month', key.split('/')[0])
        entry.update(updates, updated=now)
        edits.append((key, entry, move))
    paths, error = _save_invoice_edits(meta, edits)
    if error:
        return error
    return jsonify(success=True, count=len(ids), moved=len(paths))


# ---- 查重 API ----

# ---- 上传过程用的单文件查重接口 ----
@bp.route('/api/check-duplicate')
def api_check_duplicate():
    """检查指定文件是否与已有发票重复"""
    rel_path = request.args.get('rel_path', '')
    invoice_number = request.args.get('invoice_number', '')
    tmp_path = request.args.get('tmp_path', '')
    if len(invoice_number) > 64:
        return jsonify({'success': False, 'error': '发票号码过长'}), 400

    path = None
    if tmp_path:
        path = _own_temp_path(tmp_path)
        if path is None:
            return jsonify({'success': False, 'error': '无权限访问该临时文件'}), 403
    elif rel_path:
        if not _active_pdf_path(rel_path) or not _user_can_view(rel_path):
            return jsonify({'success': False, 'error': '无权限'}), 403
        path = _safe_join(rel_path)
    elif invoice_number and not _is_finance():
        return jsonify({'success': False, 'error': '仅财务可按发票号码独立查询'}), 403
    elif not invoice_number:
        return jsonify({'success': True, 'duplicates': []})

    duplicates = []
    index, hashes = invoice_dedupe_indexes()
    if path and os.path.isfile(path):
        duplicates = check_duplicates(os.path.relpath(path, BASE_DIR), index=index, hashes=hashes) or []

    # 同时按发票号码查
    if invoice_number:
        known = {d['path'].replace('\\', '/') for d in duplicates}
        for rp in index.get(invoice_number, []):
            rp = rp.replace('\\', '/')
            if rp not in known:
                duplicates.append({'type': '发票号码匹配', 'path': rp})
                known.add(rp)

    return jsonify({'success': True, 'duplicates': _visible_duplicates(duplicates)})


# ---- 后台任务调度 ----

@bp.route('/api/job/start', methods=['POST'])
@finance_required
def api_job_start():
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or not isinstance(data.get('type'), str)
            or data['type'] not in invoice_jobs.JOB_TYPES):
        return jsonify(error='未知任务类型'), 400
    job, created = invoice_jobs.enqueue(data['type'], current_user())
    start_invoice_worker()
    _worker_wakeup.set()
    return jsonify(job_id=job['id'], status=job['status'], created=created), 202


@bp.route('/api/jobs')
@finance_required
def api_jobs():
    return jsonify(jobs=invoice_jobs.list_jobs())


@bp.route('/api/job/<job_id>')
@finance_required
def api_job_detail(job_id):
    job = invoice_jobs.get_job(job_id)
    if job is None:
        return jsonify(error='任务不存在'), 404
    return jsonify(job)


@bp.route('/api/job/stream/<job_id>')
@finance_required
def api_job_stream(job_id):
    user = current_user()
    if invoice_jobs.get_job(job_id) is None:
        return jsonify(error='任务不存在'), 404
    return _job_sse(job_id, user['id'], user['session_version'])


# ---- 后台任务实现 ----

def _do_scan_dups(jid):
    """后台：全库查重"""
    entries = [e for e in os.listdir(BASE_DIR)
               if os.path.isdir(os.path.join(BASE_DIR, e)) and not is_skipped(e)]
    total_pdfs = 0
    for entry in entries:
        for root, dirs, files in os.walk(os.path.join(BASE_DIR, entry)):
            dirs[:] = [d for d in dirs if not is_skipped(d)]
            total_pdfs += sum(1 for f in files if f.lower().endswith('.pdf'))

    total_checked = 0
    index = {}
    for entry in entries:
        entry_path = os.path.join(BASE_DIR, entry)
        for root, dirs, files in os.walk(entry_path):
            dirs[:] = [d for d in dirs if not is_skipped(d)]
            for f in files:
                if not f.lower().endswith('.pdf'): continue
                fp = os.path.join(root, f)
                inv_num = extract_invoice_number(fp)
                if inv_num:
                    if inv_num not in index: index[inv_num] = []
                    index[inv_num].append(os.path.relpath(fp, BASE_DIR))
                    total_checked += 1
                    if total_checked % 5 == 0:
                        _update_job(jid, min(int(total_checked / max(total_pdfs, 1) * 90), 90),
                                    f'已扫描 {total_checked} 个文件...')

    dup_groups = {k: v for k, v in index.items() if len(v) > 1}
    all_dup_paths = []
    for paths in dup_groups.values(): all_dup_paths.extend(paths)
    return {
        'duplicates': dup_groups,
        'dup_count': sum(len(v) - 1 for v in dup_groups.values()),
        'all_dup_paths': list(set(all_dup_paths)),
        'total_checked': total_checked,
    }


def _file_month(entry, filename, filepath):
    """确定发票所属月份: 文件名日期 > PDF 内容日期 > 文件夹名 > 未归类"""
    info = parse_invoice_filename(filename)
    month = ''
    if info and info.get('date'):
        month = _normalize_month(info['date'][:7].replace('-', '.'))
    if not month:
        try:
            pdf_info = extract_invoice_info(filepath)
            if pdf_info.get('date'):
                month = _normalize_month(pdf_info['date'][:7].replace('-', '.'))
        except Exception:
            pass
    if not month:
        m = re.match(r'^(\d{4}\.\d{1,2})', entry)
        if m: month = _normalize_month(m.group(1))
    if not month: month = '未归类'
    return month


# ---- "整理文件"核心实现：把散落 PDF 归档到 月份/状态 并标准化命名（带进度回调）----
def _organize_impl(progress_cb=None):
    results = {'moved': 0, 'skipped': 0, 'errors': 0, 'folders_created': [],
               'empty_dirs_removed': 0, 'details': []}
    meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}

    entries = [e for e in sorted(os.listdir(BASE_DIR))
               if os.path.isdir(os.path.join(BASE_DIR, e)) and not is_skipped(e)]
    total_entries = len(entries)
    for idx, entry in enumerate(entries):
        if progress_cb: progress_cb(idx, total_entries, entry)
        entry_path = os.path.join(BASE_DIR, entry)

        if MONTH_PATTERN.match(entry):
            month = entry
            loose = [f for f in os.listdir(entry_path)
                     if os.path.isfile(os.path.join(entry_path, f)) and f.lower().endswith('.pdf')]
            for f in loose:
                old_path = os.path.join(entry_path, f)
                inv_id = f"{entry}/{f}"
                inv_meta_data = meta.get(inv_id, {})
                month2 = inv_meta_data.get('month') or _file_month(entry, f, old_path)
                status = inv_meta_data.get('status', '未报销')
                if status not in STATUS_NAMES: status = '未报销'
                target_dir = os.path.join(BASE_DIR, month2, status)
                ensure_dir(target_dir)
                if f"{month2}/{status}" not in results['folders_created']:
                    results['folders_created'].append(f"{month2}/{status}")
                new_path = os.path.join(target_dir, f)
                if os.path.normcase(old_path) == os.path.normcase(new_path):
                    results['skipped'] += 1
                else:
                    _do_move(results, meta, inv_id, old_path, new_path, month2, status)
            continue

        for root, dirs, files in os.walk(entry_path):
            dirs[:] = [d for d in dirs if not is_skipped(d)]
            for f in files:
                if not f.lower().endswith('.pdf'): continue
                old_path = os.path.join(root, f)
                inv_id = os.path.relpath(old_path, BASE_DIR).replace('\\', '/')
                inv_meta_data = meta.get(inv_id, {})
                month = inv_meta_data.get('month') or _file_month(entry, f, old_path)
                status = inv_meta_data.get('status', '')
                if not status or status not in STATUS_NAMES:
                    status = '已报销' if '已报' in entry else '未报销'
                target_dir = os.path.join(BASE_DIR, month, status)
                ensure_dir(target_dir)
                folder_key = f"{month}/{status}"
                if folder_key not in results['folders_created']:
                    results['folders_created'].append(folder_key)
                new_path = os.path.join(target_dir, f)
                if os.path.normcase(old_path) == os.path.normcase(new_path):
                    results['skipped'] += 1
                    continue
                _do_move(results, meta, inv_id, old_path, new_path, month, status)

    save_meta(meta)

    if progress_cb: progress_cb(total_entries, total_entries, '清理空目录')
    for entry in sorted(os.listdir(BASE_DIR)):
        entry_path = os.path.join(BASE_DIR, entry)
        if not os.path.isdir(entry_path) or is_skipped(entry): continue
        if MONTH_PATTERN.match(entry): continue
        removed = _remove_empty_dirs(entry_path)
        results['empty_dirs_removed'] += removed
    return results


def _do_organize(jid):
    """后台：整理文件"""
    def cb(idx, total, entry):
        _update_job(jid, int((idx / max(total, 1)) * 80), f'处理文件夹: {entry}')
    return _organize_impl(cb)


def _do_refresh(jid):
    """后台：刷新PDF金额"""
    invoices = scan_invoices(use_cache=False)
    total = len(invoices)
    cache = {}
    pdf_count = 0
    for i, inv in enumerate(invoices):
        if inv['source'] == 'PDF':
            cache[inv['id']] = {'amount': inv['amount'], 'vendor': inv['vendor'],
                                'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
            pdf_count += 1
        if (i + 1) % 5 == 0:
            _update_job(jid, int((i / max(total, 1)) * 90), f'已处理 {i + 1}/{total} 张...')
    save_cache(cache)
    return {'total': total, 'pdf_extracted': pdf_count}


def _allocated_invoice_keys(entries):
    keys = {entry['personal_invoice_key'] for entry in entries if entry.get('personal_invoice_key')}
    if not keys:
        return set()
    from modules.funds import allocated_personal_invoice_keys

    return keys.intersection(allocated_personal_invoice_keys())


def _do_delete_dups(jid):
    """后台：删除重复发票（每对保留第一个，删除其余的）"""
    _update_job(jid, 5, '扫描重复发票...')
    index = _build_invoice_number_index()
    dup_groups = {k: v for k, v in index.items() if len(v) > 1}

    deleted = []
    failed = []
    meta = load_meta()
    protected = _allocated_invoice_keys(meta.values())
    total_groups = len(dup_groups)

    _update_job(jid, 10, f'发现 {total_groups} 组重复，准备删除...')

    for gi, (inv_num, paths) in enumerate(dup_groups.items()):
        pct = 10 + int((gi / max(total_groups, 1)) * 85)
        _update_job(jid, pct, f'处理重复组 {gi + 1}/{total_groups}...')

        # 保留第一个，删除其余
        for dup_path in paths[1:]:
            dup_path = dup_path.replace('\\', '/')
            if meta.get(dup_path, {}).get('personal_invoice_key') in protected:
                continue
            fp = os.path.join(BASE_DIR, dup_path)
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
                # 删除元数据
                meta.pop(dup_path, None)
                deleted.append(dup_path)
            except Exception as e:
                failed.append({'path': dup_path, 'error': str(e)})

    save_meta(meta)
    _update_job(jid, 95, '清理元数据...')
    return {
        'deleted': len(deleted),
        'failed': len(failed),
        'groups': total_groups,
        'deleted_paths': deleted[:50],
        'failed_details': failed,
    }


# ---- 保留同步版本接口（快速调用兼容） ----

@bp.route('/api/scan-duplicates')
@finance_required
def api_scan_duplicates():
    index = _build_invoice_number_index()
    dup_groups = {k: v for k, v in index.items() if len(v) > 1}
    all_dup_paths = []
    for paths in dup_groups.values(): all_dup_paths.extend(paths)
    return jsonify({
        'success': True, 'duplicates': dup_groups,
        'dup_count': sum(len(v) - 1 for v in dup_groups.values()),
        'all_dup_paths': list(set(all_dup_paths)),
        'message': f"查重完成：发现 {sum(len(v) - 1 for v in dup_groups.values())} 个重复项",
    })


# ---- 上传 API ----

@bp.route('/api/upload', methods=['POST'])
# ---- 上传（单文件）→ 解析 → 返回临时信息（尚未入库）----
def api_upload():
    if 'file' not in request.files:
        return jsonify({'success': False, 'error': '没有上传文件'})

    file = request.files['file']
    if not file.filename.lower().endswith('.pdf'):
        return jsonify({'success': False, 'error': '仅支持PDF文件'})

    try:
        tmp_path = _save_temp_pdf(file)
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    safe_name = os.path.basename(tmp_path).split('_', 1)[-1]

    info = extract_invoice_info(tmp_path)
    fn_info = parse_invoice_filename(safe_name)
    if fn_info and fn_info.get('from_filename'):
        if not info['amount']: info['amount'] = fn_info['amount']
        if not info['date']: info['date'] = fn_info['date']
        if not info['vendor'] or info['vendor'] == safe_name: info['vendor'] = fn_info['vendor']
        if fn_info.get('category') and not info.get('category'): info['category'] = fn_info['category']

    # 查重
    duplicates = check_duplicates(os.path.relpath(tmp_path, BASE_DIR)) or []

    return jsonify({
        'success': True,
        'tmp_path': os.path.relpath(tmp_path, BASE_DIR),
        'original_name': file.filename,
        'info': info,
        'duplicates': _visible_duplicates(duplicates),
        'has_duplicate': len(duplicates) > 0,
    })


@bp.route('/api/upload/batch', methods=['POST'])
# ---- 批量上传解析（返回解析结果供确认表格）----
def api_upload_batch():
    """批量上传多个PDF，解析信息后返回列表"""
    files = request.files.getlist('files')
    if not files:
        return jsonify({'success': False, 'error': '没有上传文件'})

    results = []

    # 预建发票号码索引（一次扫描，全局复用）
    inv_index = _build_invoice_number_index()

    for file in files:
        if not file.filename.lower().endswith('.pdf'):
            results.append({'original_name': file.filename, 'error': '非PDF文件', 'success': False})
            continue

        try:
            tmp_path = _save_temp_pdf(file)
            safe_name = os.path.basename(tmp_path).split('_', 1)[-1]
        except (ValueError, OSError) as e:
            results.append({'original_name': file.filename, 'error': f'保存失败: {e}', 'success': False})
            continue

        try:
            info = extract_invoice_info(tmp_path)
        except Exception:
            info = {'amount': None, 'date': '', 'month': '', 'vendor': '', 'invoice_number': ''}

        fn_info = parse_invoice_filename(safe_name)
        if fn_info and fn_info.get('from_filename'):
            if not info['amount']: info['amount'] = fn_info['amount']
            if not info['date']: info['date'] = fn_info['date']
            if not info['vendor'] or info['vendor'] == safe_name: info['vendor'] = fn_info['vendor']

        # 快速查重（只用已缓存的发票号码索引，不读PDF）
        duplicates = []
        inv_num = info.get('invoice_number', '')
        if inv_num and inv_num in inv_index:
            duplicates = [{'type': '发票号码相同', 'path': p} for p in inv_index[inv_num]]

        results.append({
            'success': True,
            'tmp_path': os.path.relpath(tmp_path, BASE_DIR),
            'original_name': file.filename,
            'info': info,
            'duplicates': _visible_duplicates(duplicates),
            'has_duplicate': len(duplicates) > 0,
        })

    return jsonify({'success': True, 'results': results, 'total': len(results)})


@bp.route('/api/upload/cleanup', methods=['POST'])
def api_upload_cleanup():
    """删除被放弃的临时上传文件(如用户取消入库)"""
    data = request.get_json(silent=True) or {}
    paths = data.get('tmp_paths', [])
    if not isinstance(paths, list):
        return jsonify({'success': False, 'error': '临时文件列表无效'}), 400
    removed = 0
    for p in paths:
        fp = _own_temp_path(p)
        if fp:
            try:
                os.remove(fp)
                removed += 1
            except OSError:
                pass
    return jsonify({'success': True, 'removed': removed})


def _commit_upload(tmp_path, new_path, meta, rel_path, amount, vendor):
    """The caller holds the invoice lock; no cross-device copy fallback is allowed.

    Publish ownership before the atomic rename, retaining the upload on failure.
    A crash between these two steps can leave metadata without a PDF; it never
    publishes an ownerless PDF. Cache persistence is not part of the commit.
    """
    previous = load_meta()
    # Give the invoice an identity that follows normal moves. Only an
    # explicit application save can create a funds_personal_invoices row.
    meta[rel_path]['personal_invoice_key'] = uuid.uuid4().hex
    try:
        save_meta(meta)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError('入库信息保存失败，临时文件已保留，请稍后重试') from exc
    try:
        # Both paths normally share INVOICES_DIR. EXDEV is an error, not a copy.
        _snapshot_before_mutation(tmp_path, new_path)
        os.rename(tmp_path, new_path)
    except OSError as exc:
        try:
            save_meta(previous)
        except (OSError, RuntimeError) as rollback_exc:
            raise RuntimeError('文件未移动，临时文件已保留；元数据恢复失败，请联系管理员核对后重试') from rollback_exc
        raise RuntimeError('文件移动失败，临时文件已保留，请稍后重试') from exc
    try:
        cache = load_cache()
        cache[rel_path] = {'amount': amount, 'vendor': vendor,
                           'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
        save_cache(cache)
    except (OSError, RuntimeError, ValueError) as exc:
        logging.warning('Invoice committed; optional amount cache update failed: %s', exc)


@bp.route('/api/upload/confirm', methods=['POST'])
# ---- 入库确认：成员提交人/状态被服务端强制为 本人 / 未报销 ----
def api_upload_confirm():
    data = money_json()
    if error := validate_fields(data):
        return jsonify(success=False, error=error), 400
    tmp_rel = data.get('tmp_path', '')
    tmp_path = _own_temp_path(tmp_rel)
    if not tmp_path:
        return jsonify({'success': False, 'error': '临时文件不存在或不属于当前账号'}), 400
    month = _normalize_month(data.get('month', ''))
    status = data.get('status', '未报销')
    if _is_finance():
        try:
            submitter, submitter_id = _resolve_submitter(data)
        except ValueError as exc:
            return jsonify(success=False, error=str(exc)), 400
    else:
        status = '未报销'
        submitter = current_user()['name']
        submitter_id = current_user()['id']
    category = data.get('category', '')
    notes = data.get('notes', '').strip()
    amount = _valid_amount(data.get('amount', 0))
    if amount is None:
        return jsonify({'success': False, 'error': '金额必须是范围内的非负数，按分四舍五入'}), 400
    if amount <= 0:
        return jsonify(success=False, code='AMOUNT_REQUIRED', error='请先人工补录金额，按分四舍五入后必须大于 0'), 400
    vendor = data.get('vendor', '')
    invoice_number = data.get('invoice_number', '')

    if not tmp_path or not os.path.isfile(tmp_path):
        return jsonify({'success': False, 'error': '临时文件不存在'})
    if not month:
        return jsonify({'success': False, 'error': '缺少月份信息'})
    if month != '未归类' and not MONTH_PATTERN.match(month):
        return jsonify({'success': False, 'error': '月份格式无效'}), 400
    if status not in STATUS_NAMES:
        status = '未报销'
    try:
        corrected_date = _validated_invoice_date(data['date']) if 'date' in data else None
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400

    # 查重保护：服务端强制，只有财务能显式确认重复入库
    if (duplicate_error := duplicate_guard(data, os.path.relpath(tmp_path, BASE_DIR))) is not None:
        return duplicate_error

    target_dir = os.path.join(BASE_DIR, month, status)
    ensure_dir(target_dir)

    # 使用标准化命名
    new_name = _generate_standard_name(tmp_path, confirmed_amount=amount,
                                      confirmed_date=data.get('date'), confirmed_vendor=data.get('vendor'),
                                      confirmed_category=category)
    new_path = os.path.join(target_dir, new_name)
    counter = 1
    while os.path.exists(new_path):
        name, ext = os.path.splitext(new_name)
        new_path = os.path.join(target_dir, f"{name}_{counter}{ext}")
        counter += 1

    rel_path = os.path.relpath(new_path, BASE_DIR).replace('\\', '/')
    meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}
    meta[rel_path] = {
        'rel_path': rel_path, 'month': month, 'filename': os.path.basename(new_path),
        'status': status, 'submitter': submitter, 'submitter_id': submitter_id, 'notes': notes,
        'category_override': category, 'reimbursed_date': '',
        'confirmed_amount_cents': to_cents(amount),
        'invoice_number': invoice_number, 'tags': [],
        'uploaded': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    if corrected_date is not None:
        meta[rel_path]['date'] = corrected_date
        meta[rel_path]['confirmed_date'] = corrected_date
    if 'vendor' in data:
        meta[rel_path]['confirmed_vendor'] = data['vendor']
    try:
        _commit_upload(tmp_path, new_path, meta, rel_path, amount, vendor)
    except (OSError, RuntimeError) as exc:
        logging.warning('Invoice confirmation failed: %s', exc)
        return jsonify(success=False, code='UPLOAD_COMMIT_FAILED', error=str(exc)), 503

    return jsonify({'success': True, 'rel_path': rel_path, 'message': f'已入库: {os.path.basename(new_path)}',
                    'submitter_id': submitter_id, 'selection_id': invoice_selection_id(meta[rel_path]),
                    **money_fields(to_cents(amount))})


@bp.route('/api/upload/confirm/batch', methods=['POST'])
# ---- 批量入库确认（同样强制提交人/状态规则）----
def api_upload_confirm_batch():
    """批量确认上传"""
    data = money_json()
    items = data.get('items', [])
    if not isinstance(items, list) or len(items) > 200:
        return jsonify({'success': False, 'error': '批次格式无效或超过 200 张'}), 400
    if not items:
        return jsonify({'success': False, 'error': '没有待入库的发票'})

    results = []
    is_fin = _is_finance()
    cur_name = current_user()['name']
    # 预建一次查重索引与哈希表：逐张重建会把整批退化成 O(N²) 的全库解析/哈希。
    dedupe_index = _build_invoice_number_index()
    dedupe_hashes = _existing_file_hashes()
    for item in items:
        if not isinstance(item, dict):
            results.append({'file': '', 'status': 'error', 'reason': '条目格式错误'})
            continue
        if error := validate_fields(item):
            results.append({'file': item.get('original_name', ''), 'status': 'error', 'reason': error})
            continue
        tmp_rel = item.get('tmp_path', '')
        tmp_path = _own_temp_path(tmp_rel)
        month = _normalize_month(item.get('month', ''))
        status = item.get('status', '未报销')
        if is_fin:
            try:
                submitter, submitter_id = _resolve_submitter(item)
            except ValueError as exc:
                results.append({'file': item.get('original_name', ''), 'status': 'error', 'reason': str(exc)})
                continue
        else:
            status = '未报销'
            submitter = cur_name
            submitter_id = current_user()['id']
        category = item.get('category', '')
        notes = item.get('notes', '').strip()
        amount = _valid_amount(item.get('amount', 0))
        if amount is None:
            results.append({'file': item.get('original_name', ''), 'status': 'error', 'reason': '金额无效'})
            continue
        if amount <= 0:
            results.append({'file': item.get('original_name', ''), 'status': 'error',
                            'code': 'AMOUNT_REQUIRED', 'reason': '请先人工补录金额，按分四舍五入后必须大于 0'})
            continue
        vendor = item.get('vendor', '')
        original_name = item.get('original_name', '')
        invoice_number = item.get('invoice_number', '')

        if not tmp_path or not os.path.isfile(tmp_path):
            results.append({'file': original_name, 'status': 'error', 'reason': '临时文件不存在'})
            continue
        if not month:
            results.append({'file': original_name, 'status': 'error', 'reason': '缺少月份'})
            continue
        if month != '未归类' and not MONTH_PATTERN.match(month):
            results.append({'file': original_name, 'status': 'error', 'reason': '月份格式无效'})
            continue
        if status not in STATUS_NAMES:
            status = '未报销'
        try:
            corrected_date = _validated_invoice_date(item['date']) if 'date' in item else None
        except ValueError as exc:
            results.append({'file': original_name, 'status': 'error', 'reason': str(exc)})
            continue

        duplicate_error = duplicate_guard(item, os.path.relpath(tmp_path, BASE_DIR),
                                          index=dedupe_index, hashes=dedupe_hashes)
        if duplicate_error is not None:
            duplicate_response, duplicate_status = duplicate_error
            detail = duplicate_response.get_json() or {}
            results.append({
                'file': original_name, 'status': 'error', 'tmp_path': tmp_rel,
                'code': detail.get('code'), 'reason': detail.get('error', '查重失败'),
                'duplicates': detail.get('duplicates', []),
            })
            continue

        target_dir = os.path.join(BASE_DIR, month, status)
        ensure_dir(target_dir)

        new_name = _generate_standard_name(tmp_path, confirmed_amount=amount,
                                          confirmed_date=item.get('date'), confirmed_vendor=item.get('vendor'),
                                          confirmed_category=category)
        new_path = os.path.join(target_dir, new_name)
        counter = 1
        while os.path.exists(new_path):
            name, ext = os.path.splitext(new_name)
            new_path = os.path.join(target_dir, f"{name}_{counter}{ext}")
            counter += 1

        try:
            rel_path = os.path.relpath(new_path, BASE_DIR).replace('\\', '/')
            meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}
            meta[rel_path] = {
                'rel_path': rel_path, 'month': month, 'filename': os.path.basename(new_path),
                'status': status, 'submitter': submitter, 'submitter_id': submitter_id, 'notes': notes,
                'category_override': category, 'reimbursed_date': '',
                'confirmed_amount_cents': to_cents(amount),
                'invoice_number': invoice_number, 'tags': [],
                'uploaded': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            }
            if corrected_date is not None:
                meta[rel_path]['date'] = corrected_date
                meta[rel_path]['confirmed_date'] = corrected_date
            if 'vendor' in item:
                meta[rel_path]['confirmed_vendor'] = item['vendor']
            _commit_upload(tmp_path, new_path, meta, rel_path, amount, vendor)
            # 更新本次请求内的查重索引，让同一批次里的重复文件也能被拦住。
            new_digest = _file_hash(new_path)
            if new_digest:
                dedupe_hashes[os.path.normcase(os.path.abspath(new_path))] = new_digest
            if invoice_number:
                dedupe_index.setdefault(invoice_number, []).append(rel_path)
            results.append({'file': original_name, 'status': 'ok', 'path': rel_path, 'submitter_id': submitter_id,
                            'selection_id': invoice_selection_id(meta[rel_path]),
                            **money_fields(to_cents(amount))})
        except Exception as e:
            results.append({'file': original_name, 'status': 'error', 'reason': str(e)})

    ok_count = sum(1 for r in results if r['status'] == 'ok')
    err_count = sum(1 for r in results if r['status'] == 'error')
    for item, result in zip(items, results):
        result['tmp_path'] = item.get('tmp_path', '') if isinstance(item, dict) else ''
    return jsonify({
        'success': True,
        'results': results,
        'ok': ok_count,
        'error': err_count,
        'message': f'入库完成：{ok_count} 成功，{err_count} 失败',
    })


# ---- 整理 ----

@bp.route('/api/organize', methods=['POST'])
@finance_required
# ---- 整理文件（管理，后台任务）----
def api_organize():
    results = organize_all_files()
    msg = (f"整理完成：移动 {results['moved']} 个文件，"
           f"跳过 {results['skipped']} 个，"
           f"创建 {len(results['folders_created'])} 个文件夹，"
           f"清理 {results['empty_dirs_removed']} 个空目录"
           + (f"，{results['errors']} 个失败" if results['errors'] else ""))
    return jsonify({'success': True, 'results': results, 'message': msg})


@bp.route('/api/organize/preview')
@finance_required
# ---- 整理预览：返回将被归档的文件列表（前端确认后执行）----
def api_organize_preview():
    to_move = []
    meta = {k.replace('\\', '/'): v for k, v in load_meta().items()}
    for entry in os.listdir(BASE_DIR):
        entry_path = os.path.join(BASE_DIR, entry)
        if not os.path.isdir(entry_path) or is_skipped(entry): continue
        if MONTH_PATTERN.match(entry):
            for f in os.listdir(entry_path):
                fp = os.path.join(entry_path, f)
                if os.path.isfile(fp) and f.lower().endswith('.pdf'):
                    inv_id = f"{entry}/{f}"
                    inv_meta_data = meta.get(inv_id, {})
                    month2 = inv_meta_data.get('month') or _file_month(entry, f, fp)
                    status = inv_meta_data.get('status', '未报销')
                    if status not in STATUS_NAMES: status = '未报销'
                    to_move.append({'from': os.path.relpath(fp, BASE_DIR),
                                    'to': f"{month2}/{status}/{f}", 'month': month2, 'status': status})
            continue
        for root, dirs, files in os.walk(entry_path):
            dirs[:] = [d for d in dirs if not is_skipped(d)]
            for f in files:
                if not f.lower().endswith('.pdf'): continue
                old_path = os.path.join(root, f)
                inv_id = os.path.relpath(old_path, BASE_DIR).replace('\\', '/')
                inv_meta_data = meta.get(inv_id, {})
                month = inv_meta_data.get('month') or _file_month(entry, f, old_path)
                status = inv_meta_data.get('status', '')
                if not status or status not in STATUS_NAMES:
                    status = '已报销' if '已报' in entry else '未报销'
                to_move.append({'from': os.path.relpath(old_path, BASE_DIR),
                                'to': f"{month}/{status}/{f}", 'month': month, 'status': status})
    months = sorted(set(f['month'] for f in to_move))
    return jsonify({'count': len(to_move), 'files': to_move[:200], 'months': months})


# ---- 其他 ----

@bp.route('/api/refresh', methods=['POST'])
@finance_required
# ---- 刷新 PDF 金额（管理，后台任务）----
def api_refresh():
    _snapshot_before_mutation()
    g.invoice_snapshot_force = True
    invoices = scan_invoices(use_cache=False)
    cache = {}
    for inv in invoices:
        if inv['source'] == 'PDF':
            cache[inv['id']] = {'amount': inv['amount'], 'vendor': inv['vendor'],
                                'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
    save_cache(cache)
    g.invoice_snapshot_scanned = invoices
    pdf_count = sum(1 for i in invoices if i['source'] == 'PDF')
    return jsonify({'success': True, 'total': len(invoices), 'pdf_extracted': pdf_count,
                    'message': f"刷新完成：共 {len(invoices)} 张，{pdf_count} 张从PDF提取金额"})


@bp.route('/api/open_file')
# ---- 打开文件：返回浏览器预览 URL（成员需为提交人本人）----
def api_open_file():
    rel_path = request.args.get('rel_path', '')
    fp = _active_pdf_path(rel_path)
    if fp and os.path.isfile(fp):
        if not _user_can_view(rel_path):
            return jsonify({'success': False, 'error': '无权限'}), 403
        normalized = rel_path.replace('\\', '/')
        url = '/invoices/file/' + '/'.join(quote(seg) for seg in normalized.split('/') if seg)
        return jsonify({'success': True, 'url': url})
    return jsonify({'success': False, 'error': '文件不存在'}), 404


@bp.route('/api/open_folder')
@finance_required
# ---- 打开文件夹：服务端部署不支持（保留接口，返回提示）----
def api_open_folder():
    return jsonify({'success': False, 'error': '服务端部署不支持直接打开文件夹'})


@bp.route('/api/export', methods=['POST'])
@finance_required
# ---- 导出 CSV（管理）----
def api_export():
    invoices = scan_invoices()
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['月份', '文件夹', '状态', '提交人', '序号', '类别', '金额', '金额来源',
                     '供应商', '开票日期', '报销日期', '备注', '发票号码', '文件名', '文件路径'])
    for i in invoices:
        row = [i['month'], i['folder'], i['status'], i.get('submitter', ''),
               i['seq'], i['category'], str(i['amount']), i['source'],
               i['vendor'], i['date'], i.get('reimbursed_date', ''),
               i.get('notes', ''), i.get('invoice_number', ''),
               i['filename'], i.get('rel_path', '')]
        writer.writerow([safe_csv_cell(value) for value in row])
    csv_path = os.path.join(BASE_DIR, '发票汇总.csv')
    fd, tmp_path = tempfile.mkstemp(prefix='.invoice-export-', suffix='.tmp', dir=BASE_DIR)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8-sig', newline='') as stream:
            stream.write(output.getvalue())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, csv_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    return jsonify({'success': True, 'path': csv_path, 'count': len(invoices)})


@bp.route('/api/export/download')
@finance_required
def api_export_download():
    """真正下载 CSV，不再只把文件生成到服务器目录。"""
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['月份', '文件夹', '状态', '提交人', '序号', '类别', '金额', '金额来源',
                     '供应商', '开票日期', '报销日期', '备注', '发票号码', '文件名', '文件路径'])
    for inv in g.invoice_snapshot_records:
        writer.writerow([safe_csv_cell(value) for value in (
            inv.get('month', ''), inv.get('folder', ''), inv.get('status', ''),
            inv.get('submitter', ''), inv.get('seq', ''), inv.get('category', ''),
            inv.get('amount', 0), inv.get('source', ''), inv.get('vendor', ''),
            inv.get('date', ''), inv.get('reimbursed_date', ''), inv.get('notes', ''),
            inv.get('invoice_number', ''), inv.get('filename', ''), inv.get('rel_path', ''),
        )])
    buffer = io.BytesIO(output.getvalue().encode('utf-8-sig'))
    buffer.seek(0)
    return send_file(buffer, mimetype='text/csv; charset=utf-8', as_attachment=True,
                     download_name='invoices_' + datetime.now().strftime('%Y%m%d') + '.csv')


# ---- 打包发票 zip：排除 .uploads / __pycache__ / 往届发票.zip ----
def build_invoices_zip(out_path):
    with _invoice_lock:
        return write_invoice_archive(BASE_DIR, out_path)


@bp.route('/api/export_zip')
@finance_required
# ---- 导出压缩包：生成到 /tmp 并作为附件下载（管理）----
def api_export_zip():
    # Each response owns its file, so a later export cannot overwrite a download.
    out = tempfile.TemporaryFile()
    try:
        build_invoices_zip(out)
        out.seek(0)
        stamp = datetime.now().strftime('%Y%m%d')
        response = send_file(out, mimetype='application/zip', as_attachment=True,
                             download_name=f'invoices_{stamp}.zip')
        response.call_on_close(out.close)
        return response
    except BaseException:
        out.close()
        raise


# ===================== 集成适配 =====================

_SNAPSHOT_READ_ENDPOINTS = {'invoices.api_invoices', 'invoices.api_stats',
                            'invoices.api_submitters', 'invoices.api_export_download'}
_SNAPSHOT_WRITE_ENDPOINTS = {'invoices.api_invoice_update', 'invoices.api_invoice_batch',
                            'invoices.api_correct_amount',
                            'invoices.api_invoice_trash', 'invoices.api_invoice_restore',
                            'invoices.api_upload_confirm', 'invoices.api_upload_confirm_batch',
                            'invoices.api_organize', 'invoices.api_refresh'}


@bp.before_request
# ---- 模块守卫：登录即可访问（管理接口与数据级权限在各自位置控制）----
def _invoices_guard():
    user = current_user()
    if user is None:
        if '/api/' in request.path:
            return jsonify({'success': False, 'error': '未登录'}), 401
        return redirect('/login')
    start_invoice_worker()
    if request.endpoint in _SNAPSHOT_READ_ENDPOINTS:
        try:
            records = (_read_invoice_snapshot(user, include_personal_key=True)
                       if _personal_view() and request.endpoint in {'invoices.api_invoices', 'invoices.api_stats'}
                       else _read_invoice_snapshot(user))
        except (OSError, RuntimeError, ValueError) as exc:
            logging.warning('无法读取发票快照: %s', exc)
            records = None
            g.invoice_snapshot_state = 'failed'
        if records is None:
            failed = g.invoice_snapshot_state == 'failed'
            reply = jsonify(success=False,
                            code='INVOICE_SNAPSHOT_FAILED' if failed else 'INVOICE_SNAPSHOT_INITIALIZING',
                            error='发票快照初始化失败，请联系财务刷新重试' if failed else '发票快照正在初始化，请稍后重试')
            reply.status_code = 503
            reply.headers['Retry-After'] = '2'
            return reply
        g.invoice_snapshot_records = records
        return None
    if request.endpoint not in {'invoices.index', 'invoices.api_job_stream', 'invoices.api_job_start',
                                'invoices.api_job_detail', 'invoices.api_jobs', 'invoices.api_owners'}:
        if not _invoice_lock.acquire(timeout=_INVOICE_LOCK_TIMEOUT):
            # 拿不到锁时返回可重试的 503，而不是让请求无限期挂着。
            message = '发票系统正忙，请稍后重试'
            reply = (jsonify({'success': False, 'error': message}) if '/api/' in request.path
                     else Response(message + '\n', mimetype='text/plain'))
            reply.status_code = 503
            reply.headers['Retry-After'] = '5'
            return reply
        g.invoice_lock_held = True
    return None


def _file_stamp(path):
    try:
        stat = os.stat(path)
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


def _snapshot_before_mutation(*paths):
    # Called only after business validation, immediately before an actual
    # metadata/file operation. Track affected paths, never walk all PDFs here.
    if not has_request_context() or request.endpoint not in _SNAPSHOT_WRITE_ENDPOINTS:
        return
    if not hasattr(g, 'invoice_snapshot_change'):
        change = {'meta': load_meta(), 'files': {}, 'state': load_json(SNAPSHOT_STATE_FILE),
                  'state_exists': os.path.exists(SNAPSHOT_STATE_FILE)}
        _begin_invoice_snapshot()
        g.invoice_snapshot_change = change
    for path in paths:
        g.invoice_snapshot_change['files'].setdefault(path, _file_stamp(path))


def _complete_request_snapshot(failed=False):
    change = g.pop('invoice_snapshot_change', None)
    if change is None:
        return
    try:
        changed = (g.pop('invoice_snapshot_force', False) or change['meta'] != load_meta()
                   or any(_file_stamp(path) != before for path, before in change['files'].items()))
        if changed:
            _publish_invoice_snapshot(g.pop('invoice_snapshot_scanned', None))
            if failed:
                # A failed batch can still have durable partial writes. Publish
                # their complete truth, but retain the visible failure warning.
                _fail_invoice_snapshot()
        elif change['state_exists']:
            save_json(SNAPSHOT_STATE_FILE, change['state'])
        elif os.path.exists(SNAPSHOT_STATE_FILE):
            os.remove(SNAPSHOT_STATE_FILE)
    except (OSError, RuntimeError, ValueError):
        _fail_invoice_snapshot()


@bp.after_request
def _finish_invoice_snapshot(response):
    _complete_request_snapshot(response.status_code >= 500)
    if hasattr(g, 'invoice_snapshot_state'):
        response.headers['X-Invoice-Snapshot-State'] = g.invoice_snapshot_state
        if getattr(g, 'invoice_snapshot_updated_at', ''):
            response.headers['X-Invoice-Snapshot-Updated-At'] = g.invoice_snapshot_updated_at
    return response


@bp.teardown_request
def _release_invoice_lock(exc):
    _complete_request_snapshot(failed=True)
    if getattr(g, 'invoice_lock_held', False):
        g.invoice_lock_held = False
        _invoice_lock.release()


@bp.route('/file/<path:rel>')
# ---- 文件下发：/invoices/file/<path>（成员仅能取自己的发票）----
def invoice_file(rel):
    fp = _active_pdf_path(rel)
    if not fp or not os.path.isfile(fp):
        return '文件不存在', 404
    if not _user_can_view(rel):
        return '无权限', 403
    return send_file(fp)


# ---- 启动迁移：把 Windows 时代元数据/缓存中的反斜杠键统一为正斜杠 ----
def _normalize_windows_keys():
    meta = load_meta()
    norm = {}
    changed = False
    for key, value in meta.items():
        nk = key.replace('\\', '/')
        if nk != key:
            changed = True
        norm[nk] = value
    if changed:
        save_meta(norm)
    cache = load_cache()
    norm = {}
    changed = False
    for key, value in cache.items():
        nk = key.replace('\\', '/')
        if nk != key:
            changed = True
        norm[nk] = value
    if changed:
        save_cache(norm)


# ---- 启动文件维护也必须与其他进程共享同一把锁 ----
with _invoice_lock:
    _normalize_windows_keys()
    _migrate_cache_amounts()
    build_folder_structure()
    ensure_dir(UPLOAD_DIR)
    cleanup_uploads()
    _begin_invoice_snapshot()
    _publish_invoice_snapshot()
