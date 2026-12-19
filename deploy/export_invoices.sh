#!/usr/bin/env bash
set -euo pipefail
# ============================================================
# 发票整包导出脚本（命令行用；网页端的"导出压缩包"是同一逻辑）
# 用法：/opt/rm-progress/deploy/export_invoices.sh [输出路径]
# 默认输出 /tmp/invoices_export.zip（仅在册发票和对应元数据，不含回收站及历史缓存）
# ============================================================

APP_DIR="${APP_DIR:-/opt/rm-progress}"
CODE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${INVOICES_DIR:-$APP_DIR/data/invoices}"
OUT="${1:-/tmp/invoices_export.zip}"

python3 - "$SRC" "$OUT" "$CODE_DIR" <<'EOF'
import os
import sys

src, dst = sys.argv[1], sys.argv[2]
sys.path.insert(0, sys.argv[3])
from modules.invoice_storage import InvoiceFileLock, write_invoice_archive

with InvoiceFileLock(os.path.join(src, '.invoice.lock')):
    count = write_invoice_archive(src, dst)

size_mb = os.path.getsize(dst) / 1024 / 1024
print(f"packed {count} files, {size_mb:.1f} MB -> {dst}")
EOF
