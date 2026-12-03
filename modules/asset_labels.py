"""Read-only, millimetre-accurate vector PDF asset labels.

Layout choices and geometry mirror static/asset-label-layout.js. Unit labels
append the stable U: identity to their M: model code, independently of vendor SN.
"""
from io import BytesIO
from math import floor, isfinite
from pathlib import Path
import re

from flask import Blueprint, request, send_file, jsonify, abort
from common import BASE_DIR, get_db, login_required
from modules.asset_cache import file_version, pdf_vendor_lock, send_public_file
from modules.assets import Invalid, row
from modules.asset_specs import specification_groups, supplier_data, supplier_rows

bp = Blueprint("asset_labels", __name__)
TEXT_FIELDS = {"name": True, "spec": True, "manufacturer": False, "supplier": False,
               "serial": True, "code": True}


@bp.get("/vendor/pdfjs/<path:resource>")
@bp.get("/vendor/pdfjs/v/<version>/<path:resource>")
def pdf_resource(resource, version=None):
    """Expose only pinned public PDF.js assets, never the client source tree."""
    frontend = Path(BASE_DIR) / "clients" / "frontend"
    revision, locked = pdf_vendor_lock(frontend)
    root = (frontend / "vendor" / "pdfjs").resolve()
    target = (root / resource).resolve()
    if resource not in locked or not target.is_relative_to(root) or (version is not None and version != revision):
        abort(404)
    actual = file_version(root, resource)
    if actual != locked[resource]:
        abort(404)
    return send_public_file(root, resource, actual, legacy_max_age=86400, pinned_path=version is not None,
                            mime="text/javascript" if resource.endswith(".mjs") else None)


def _clamp(value, low, high):
    return max(low, min(high, value))


def label_geometry(width, height, preferred="auto", *, show_text=True, show_qr=True, show_barcode=True):
    """Return rectangles measured from the label's top-left, in millimetres."""
    w, h = float(width), float(height)
    if not isfinite(w) or not isfinite(h) or not 6 <= w <= 190 or not 6 <= h <= 270:
        raise Invalid("标签宽度 6–190 mm，高度 6–270 mm")
    if preferred not in ("auto", "wide", "compact"):
        raise Invalid("标签布局无效")
    if any(type(value) is not bool for value in (show_text, show_qr, show_barcode)):
        raise Invalid("标签显示设置无效")
    if not any((show_text, show_qr, show_barcode)):
        raise Invalid("文字、二维码和条形码至少保留一项")
    mode = "wide" if preferred == "auto" and w / h >= 1.5 and w >= 36 and h >= 20 else (
        "compact" if preferred == "auto" else preferred
    )
    pad = _clamp(min(w, h) * .045, .75, 1.6)
    gap = _clamp(min(w, h) * .035, .55, 1.3)
    code_pad = .4
    code_width, code_height = w - 2 * code_pad, h - 2 * code_pad
    text_width = w - 2 * pad
    if mode == "wide" and show_qr and show_barcode:
        side = min(code_height, (code_width - gap) / 2)
        qr = (w - code_pad - side, (h - side) / 2, side, side)
        barcode_right = qr[0] - gap
        bar_height = code_height * .38
        bar_top = h - code_pad - bar_height if show_text else (h - bar_height) / 2
        barcode = (code_pad, bar_top, barcode_right - code_pad, bar_height)
        text = (pad, pad, barcode_right - pad, bar_top - gap - pad) if show_text else None
        return {"mode": mode, "text": text, "qr": qr, "barcode": barcode}
    text = qr = barcode = None
    content_bottom = h - code_pad
    if show_barcode:
        if show_qr or show_text:
            bar_height = code_height * (.26 if show_qr else .38)
            bar_top = h - code_pad - bar_height
            barcode = (code_pad, bar_top, code_width, bar_height)
            content_bottom = bar_top - gap
        else:
            barcode = (code_pad, code_pad, code_width, code_height)
    if show_qr and show_text:
        content_height = content_bottom - code_pad
        # Protect a readable text column while giving the QR the full remaining height.
        if mode == "compact" and content_height > w:
            text_height = (content_bottom - pad) * .32
            qr_top = pad + text_height + gap
            side = min(code_width, content_bottom - qr_top)
            text = (pad, pad, text_width, text_height)
            qr = ((w - side) / 2, content_bottom - side, side, side)
        else:
            side = min(content_height, w - code_pad - pad - gap - text_width * .32)
            qr = (w - code_pad - side, code_pad + (content_height - side) / 2, side, side)
            text = (pad, pad, qr[0] - gap - pad, content_bottom - pad)
    elif show_qr:
        side = min(code_width, content_bottom - code_pad)
        qr = ((w - side) / 2, code_pad + (content_bottom - code_pad - side) / 2, side, side)
    elif show_text:
        text = (pad, pad, text_width, min(h - pad, content_bottom) - pad)
    return {"mode": mode, "text": text, "qr": qr, "barcode": barcode}


def _wrap_text(text, size, max_width, stretch, metrics, font, max_lines=2):
    """Split at character boundaries. Clip only when the print area is too small."""
    result, line = [], ""
    value = " ".join(str(text or "").split())
    for char in value:
        if line and metrics.stringWidth(line + char, font, size) * stretch > max_width:
            result.append(line)
            line = ""
        line += char
        if len(result) >= max_lines:
            break
    if line and len(result) < max_lines:
        result.append(line)
    if len(result) == max_lines:
        consumed = sum(map(len, result))
        if consumed < len(value):
            tail = result[-1]
            while tail and metrics.stringWidth(tail + "…", font, size) * stretch > max_width:
                tail = tail[:-1]
            result[-1] = tail + "…" if tail else ""
    return result


def _text_lines(fields, width, height, stretch, auto_fit, metrics, font):
    """Fit all fields together; manual mode keeps requested sizes and clips safely.

    Fields contain (text, requested point size, overflow). Reserve one line for
    each remaining field so a long name cannot hide the model, SN or unit code.
    """
    fields = [(value, size, overflow) for value, size, overflow in fields if value]

    def measure(factor):
        return [(max(4, size * factor), _wrap_text(
            value, max(4, size * factor), width, stretch, metrics, font,
            max_lines=120 if overflow == "wrap" else 1,
        )) for value, size, overflow in fields]

    factor, measured = 1, measure(1)
    if auto_fit:
        for _ in range(50):
            if sum(size * 1.16 * len(lines) for size, lines in measured) <= height:
                break
            factor *= .94
            measured = measure(factor)
            if all(size <= 4 for size, _ in measured):
                break
    result, cursor = [], 0
    for i, (value, _, overflow) in enumerate(fields):
        size = measured[i][0]
        reserved = sum(other_size * 1.16 for other_size, _ in measured[i + 1:])
        room = max(0, int((height - cursor - reserved + 1e-7) / (size * 1.16)))
        # If even one line per field cannot fit, use the visible area in order.
        if room == 0:
            room = max(0, int((height - cursor + 1e-7) / (size * 1.16)))
        if not room:
            continue
        lines = _wrap_text(value, size, width, stretch, metrics, font,
                           max_lines=room if overflow == "wrap" else 1)
        for line in lines:
            result.append((line, size, cursor + size * .88))
            cursor += size * 1.16
    return result


def draw_label(doc, code, fields, h, boxes, font_width, auto_fit):
    """Draw text, QR and vector Code128 without stretching the overall design."""
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.graphics.barcode import code128, qr

    horizontal = font_width / 100
    font_name = "STSong-Light"
    if boxes["text"]:
        tx, ty, tw, th = boxes["text"]
        doc.saveState()
        clip = doc.beginPath()
        clip.rect(tx * mm, (h - ty - th) * mm, tw * mm, th * mm)
        doc.clipPath(clip, stroke=0)
        for value, size, baseline in _text_lines(fields, tw * mm, th * mm, horizontal,
                                                auto_fit, pdfmetrics, font_name):
            doc.saveState()
            doc.translate(tx * mm, (h - ty) * mm - baseline)
            doc.scale(horizontal, 1)
            doc.setFont(font_name, size)
            doc.drawString(0, 0, value)
            doc.restoreState()
        doc.restoreState()

    if boxes["qr"]:
        qx, qy, qw, qh = boxes["qr"]
        widget = qr.QrCodeWidget(code, barLevel="M")
        widget.qr.make()
        count, border = widget.qr.getModuleCount(), widget.barBorder
        cell = min(qw, qh) * mm / (count + 2 * border)
        # A single filled path prevents antialias seams between separately
        # painted rows from breaking finder patterns at certain preview scales.
        path = doc.beginPath()
        for r, cells in enumerate(widget.qr.modules):
            start = None
            for c, dark in enumerate([*cells, False]):
                if dark and start is None:
                    start = c
                elif not dark and start is not None:
                    path.rect(qx * mm + (start + border) * cell,
                              (h - qy - qh) * mm + (count + border - r - 1) * cell,
                              (c - start) * cell, cell)
                    start = None
        doc.saveState()
        doc.setFillColorRGB(0, 0, 0)
        doc.drawPath(path, stroke=0, fill=1)
        doc.restoreState()

    if boxes["barcode"]:
        bx, by, bw, bh = boxes["barcode"]
        module = .23 * mm
        # Code 128 reserves ten narrow modules at each end. Scale those
        # quiet zones with the bars so the complete symbol fills its box.
        barcode = code128.Code128(code, barHeight=bh * mm, barWidth=module, quiet=True,
                                  lquiet=10 * module, rquiet=10 * module)
        scale_x = bw * mm / barcode.width
        doc.saveState()
        doc.translate(bx * mm, (h - by - bh) * mm)
        doc.scale(scale_x, 1)
        barcode.drawOn(doc, 0, 0)
        doc.restoreState()


def _sheet_positions(w, h, margin_x, margin_y, gap_x, gap_y, start_slot):
    for value, limit in ((margin_x, 100), (margin_y, 140), (gap_x, 100), (gap_y, 100)):
        if not isfinite(value) or not 0 <= value <= limit:
            raise Invalid("A4 边距或标签间距超出范围")
    cols = floor((210 - 2 * margin_x + gap_x + 1e-8) / (w + gap_x))
    rows = floor((297 - 2 * margin_y + gap_y + 1e-8) / (h + gap_y))
    if cols < 1 or rows < 1:
        raise Invalid("当前尺寸与边距无法在 A4 纸上排下一张标签")
    if type(start_slot) is not int or not 1 <= start_slot <= cols * rows:
        raise Invalid(f"首页起始格须为 1–{cols * rows}")
    return cols, rows


def build_labels_pdf(records, w, h, paper="thermal", layout="auto", font=11, font_width=88, *,
                     copies=1, margin_x=10, margin_y=10, gap_x=0, gap_y=0, start_slot=1, **settings):
    """Vector PDF with unchanged database identities and no printer-side scaling."""
    from reportlab.pdfgen import canvas
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    visibility = {key: settings.get(key, True) for key in ("show_text", "show_qr", "show_barcode")}
    label_geometry(w, h, layout, **visibility)
    if paper not in ("thermal", "a4"):
        raise Invalid("纸张类型无效")
    if not isfinite(font) or not 6 <= font <= 18 or not isfinite(font_width) or not 70 <= font_width <= 110:
        raise Invalid("字体参数无效")
    auto_fit = settings.get("auto_fit", True)
    if type(auto_fit) is not bool:
        raise Invalid("自动字号设置无效")
    styles = {}
    for key, default_on in TEXT_FIELDS.items():
        enabled = settings.get("show_" + key, default_on)
        if type(enabled) is not bool:
            raise Invalid("标签文字显示设置无效")
        size = settings.get(key + "_font", font if key == "name" else max(4, font * .77))
        overflow = settings.get(key + "_overflow", "wrap" if key in ("name", "spec") else "truncate")
        if not isinstance(size, (int, float)) or not isfinite(size) or not 4 <= size <= 36:
            raise Invalid("各项文字字号须为 4–36 pt")
        if overflow not in ("wrap", "truncate"):
            raise Invalid("过长文字处理方式无效")
        if visibility["show_text"] and enabled:
            styles[key] = (size, overflow)
    if not any((styles, visibility["show_qr"], visibility["show_barcode"])):
        raise Invalid("文字、二维码和条形码至少保留一项")
    if type(copies) is not int or not 1 <= copies <= 100 or len(records) * copies > 100:
        raise Invalid("每次最多打印 100 张标签，请减少份数或分批打印")
    if paper == "a4":
        cols, rows = _sheet_positions(w, h, margin_x, margin_y, gap_x, gap_y, start_slot)
    else:
        cols = rows = start_slot = 1
        margin_x = margin_y = gap_x = gap_y = 0
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    output = BytesIO()
    page_w, page_h = (210, 297) if paper == "a4" else (w, h)
    doc = canvas.Canvas(output, pagesize=(page_w * mm, page_h * mm))
    count = cols * rows
    index = start_slot - 1
    for record in records:
        code, name, serial, specification, manufacturer, supplier = (*record, "", "", "")[:6]
        values = {
            "name": name, "spec": specification, "manufacturer": manufacturer, "supplier": supplier,
            "serial": "SN " + serial.strip() if serial.strip() else "", "code": code,
        }
        fields = [(values[key], *style) for key, style in styles.items() if values[key].strip()]
        if not any((fields, visibility["show_qr"], visibility["show_barcode"])):
            raise Invalid("有标签缺少所选文字，请勾选其他文字、二维码或条形码")
        boxes = label_geometry(w, h, layout, **{**visibility, "show_text": bool(fields)})
        for _ in range(copies):
            position = index % count
            if index and position == 0:
                doc.showPage()
            x = margin_x + (position % cols) * (w + gap_x)
            y = page_h - margin_y - (position // cols) * (h + gap_y) - h
            doc.saveState()
            doc.translate(x * mm, y * mm)
            draw_label(doc, code, fields, h, boxes, font_width, auto_fit)
            doc.restoreState()
            index += 1
    doc.save()
    output.seek(0)
    return output


def _manufacturer_codes(db, item_ids, unit_ids):
    item_marks = ",".join("?" for _ in item_ids)
    unit_marks = ",".join("?" for _ in unit_ids) or "NULL"
    by_item, by_unit = {}, {}
    for record in db.execute(
        f"SELECT item_id,unit_id,code FROM asset_code_aliases WHERE namespace='raw' "
        f"AND (item_id IN ({item_marks}) OR unit_id IN ({unit_marks})) ORDER BY id",
        (*item_ids, *unit_ids),
    ):
        if record["unit_id"] is not None:
            by_unit.setdefault(record["unit_id"], []).append(record["code"])
        else:
            by_item.setdefault(record["item_id"], []).append(record["code"])
    return by_item, by_unit


@bp.get("/api/assets/labels.pdf")
@login_required
def labels():
    try:
        ids = request.args.get("ids", "").split(",")
        kind = request.args.get("kind", "unit")
        if kind not in ("unit", "item", "spec"):
            raise Invalid("标签类型无效")
        valid_id = (lambda x: bool(re.fullmatch(r"[0-9a-f]{20}", x))) if kind == "spec" else (
            lambda x: x.isascii() and x.isdigit() and len(x) <= 18 and int(x) >= 1)
        if not 1 <= len(ids) <= 100 or not all(valid_id(x) for x in ids):
            raise Invalid("请选择 1 至 100 张标签")
        try:
            w = float(request.args.get("width", "50"))
            h = float(request.args.get("height", "30"))
            font = float(request.args.get("font", "11"))
            font_width = float(request.args.get("font_width", "88"))
            settings = {key + "_font": float(request.args[key + "_font"])
                        for key in TEXT_FIELDS if key + "_font" in request.args}
        except ValueError:
            raise Invalid("标签尺寸或字体参数无效") from None
        for key in TEXT_FIELDS:
            if key + "_overflow" in request.args:
                settings[key + "_overflow"] = request.args[key + "_overflow"]
        switches = dict.fromkeys(("show_text", "show_qr", "show_barcode", "auto_fit"), True)
        switches.update(("show_" + key, enabled) for key, enabled in TEXT_FIELDS.items())
        for key, default in switches.items():
            value = request.args.get(key, "true" if default else "false")
            if value not in ("true", "false", "1", "0"):
                raise Invalid("标签显示或自动字号设置无效")
            settings[key] = value in ("true", "1")
        paper = request.args.get("paper", "thermal")
        layout = request.args.get("layout", "auto")
        try:
            settings["copies"] = int(request.args.get("copies", "1"))
            if paper == "a4":
                settings["start_slot"] = int(request.args.get("start_slot", "1"))
                for key, default in (("margin_x", 10), ("margin_y", 10), ("gap_x", 0), ("gap_y", 0)):
                    settings[key] = float(request.args.get(key, default))
        except ValueError:
            raise Invalid("打印份数或 A4 排版参数无效") from None
        label_geometry(w, h, layout)
        db = get_db()
        records = []
        if kind == "spec":
            items = [dict(record, available=0) for record in db.execute("SELECT * FROM asset_items ORDER BY name,specification,id")]
            groups = {group["id"]: group for group in specification_groups(items, supplier_data(db))}
            for identity in dict.fromkeys(ids):
                group = groups.get(identity)
                if group is None:
                    raise Invalid("规格已变更或不存在，请刷新库存后重新选择")
                records.append((f"S:{identity.upper()}", group["label"], "", group["unit"]))
        else:
            identities = list(dict.fromkeys(map(int, ids)))
            entries = []
            for identity in identities:
                unit = row(db, "asset_units", identity) if kind == "unit" else None
                item = row(db, "asset_items", unit["item_id"] if unit else identity)
                entries.append((identity, unit, item))
            item_ids = list(dict.fromkeys(item["id"] for _, _, item in entries))
            raw_items, raw_units, suppliers = {}, {}, {}
            if settings["show_text"] and settings["show_manufacturer"]:
                raw_items, raw_units = _manufacturer_codes(db, item_ids, identities if kind == "unit" else [])
            if settings["show_text"] and settings["show_supplier"]:
                for source in supplier_rows(db, item_ids):
                    suppliers.setdefault(source["item_id"], []).append(source["code"])
            for identity, unit, item in entries:
                serial = unit["serial"] if unit else ""
                raw_codes = raw_items.get(item["id"], []) + (raw_units.get(identity, []) if unit else [])
                # A scanned unit SN is also stored as a raw alias. Print it through the SN switch.
                if unit and serial:
                    raw_codes = [code for code in raw_codes if code[:120] != serial]
                records.append((
                    f"M:{item['id']}/U:{identity}" if unit else f"M:{identity}",
                    item["name"],
                    serial,
                    item["specification"],
                    " / ".join(dict.fromkeys(raw_codes)),
                    " / ".join(suppliers.get(item["id"], [])),
                ))
        output = build_labels_pdf(records, w, h, paper, layout, font, font_width, **settings)
        response = send_file(output, mimetype="application/pdf", as_attachment=True, download_name="asset-labels.pdf")
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except Invalid as error:
        return jsonify(ok=False, error=error.message), error.status
