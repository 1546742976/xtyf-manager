"""Normalize common passive-component specs for suggestions and stock totals."""
import json
import hashlib
import re
import unicodedata
from decimal import Decimal


PACKAGES = r"01005|0201|0402|0603|0805|1206|1210|1806|1812|2010|2220|2512"
NUMBER = r"(?:[0-9]{1,12}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})"
TOKEN = rf"(?<![a-z0-9./]){NUMBER}"
PREFIX = {"p": -12, "n": -9, "u": -6, "m": -3, "": 0, "k": 3, "meg": 6, "g": 9}


def normalized(value):
    return unicodedata.normalize("NFKC", value or "").replace("μ", "u").replace("µ", "u")


def piece_unit(unit):
    return "个" if unit.casefold() in {"个", "颗", "只", "pcs", "pc"} else unit


def _value(value, suffix, prefixes=""):
    match = re.search(rf"({TOKEN})(?:/({NUMBER}))?\s*({prefixes})\s*{suffix}(?![a-z0-9])", value, re.I)
    if not match:
        return None
    denominator = Decimal(match[2] or "1")
    if not denominator:
        return None
    prefix = "meg" if match[3] == "M" else match[3].lower()
    return Decimal(match[1]).scaleb(PREFIX[prefix]) / denominator


def _display(value, units):
    if not value:
        return "0" + next(suffix for exponent, suffix in units if exponent == 0)
    for exponent, suffix in units:
        scaled = value.scaleb(-exponent)
        if scaled >= 1 or exponent == units[-1][0]:
            return format(scaled.normalize(), "f") + suffix


def passive_spec(item, product=None):
    product = product or {}
    name, specification = (normalized(item.get(k)) for k in ("name", "specification"))
    description = normalized(product.get("description"))
    parameters = product.get("parameters", {})
    combined = " ".join((normalized(" ".join(parameters.values())), description, name, specification))
    package = normalized(product.get("package"))
    case_text = package or " ".join((specification, name))
    known_package = re.search(rf"\b({PACKAGES})\b", case_text)
    can_size = re.search(r"\bD([0-9.]+)\s*[x×]\s*L([0-9.]+)\s*mm\b", case_text, re.I)
    if not known_package and not can_size:
        return None
    case = known_package[1] if known_package else f"D{can_size[1]}×L{can_size[2]}mm"
    capacitance = _value(combined, "f", "p|n|u|m|")
    resistance = _value(combined, r"ω|ohms?", "meg|k|g|m|")
    extras = ()
    category = (product.get("category", "") + " " + item.get("category", "") + " " + name).lower()
    if resistance is None and re.search(r"电阻|resistor", category):
        shorthand = re.search(rf"({TOKEN})\s*([kM])(?![\w.])", combined)
        if shorthand:
            resistance = Decimal(shorthand[1]).scaleb(3 if shorthand[2] == "k" else 6)
    if capacitance is not None and resistance is None:
        kind, nominal = "电容", capacitance
        rating = _value(combined, "v")
        technology = re.search(r"\b(C0G|NP0|X[5-8][R-S]|X7T|Y5V|Z5U|U2J)\b", combined, re.I)
        material = technology[1].upper().replace("NP0", "C0G") if technology else ""
        if not material and re.search(r"(铝电解|alumin(?:um|ium) electrolytic)", category):
            material = "铝电解"
        nominal_units = [(0, "F"), (-3, "mF"), (-6, "µF"), (-9, "nF"), (-12, "pF")]
        rating_units = [(0, "V")]
    elif resistance is not None and capacitance is None:
        kind, nominal = "电阻", resistance
        rating = _value(combined, "w", "m|u|")
        technology = re.search(r"厚膜|薄膜|thick[ -]?film|thin[ -]?film", category + " " + combined.lower())
        material = ({"厚膜": "厚膜", "薄膜": "薄膜"}.get(technology[0])
                    or ("厚膜" if technology[0].startswith("thick") else "薄膜")) if technology else ""
        nominal_units = [(6, "MΩ"), (3, "kΩ"), (0, "Ω"), (-3, "mΩ")]
        rating_units = [(0, "W"), (-3, "mW")]
        voltage = _value(combined, "v")
        tempco = re.search(r"(?:±\s*)?([0-9]+)\s*ppm\s*/", combined, re.I)
        extras = (voltage, int(tempco[1]) if tempco else None)
    else:
        return None
    match = re.search(r"±\s*(\d{1,12}(?:\.\d{1,12})?)\s*%", combined)
    tolerance = Decimal(match[1]) if match else None
    label = [kind, case, _display(nominal, nominal_units)]
    if tolerance is not None:
        label.append("±" + format(tolerance.normalize(), "f") + "%")
    if rating is not None:
        label.append(_display(rating, rating_units))
    if material:
        label.append(material)
    if extras:
        voltage, tempco = extras
        if voltage is not None:
            label.append(_display(voltage, [(0, "V")]))
        if tempco is not None:
            label.append(f"{tempco} ppm/℃")
    return (kind, case, nominal), (tolerance, rating, material, *extras), " · ".join(label)


def supplier_rows(db, item_ids=None):
    if item_ids is not None and not item_ids:
        return []
    where = "WHERE bindings.item_id IN (" + ",".join("?" for _ in item_ids) + ")" if item_ids else ""
    return db.execute(f"""
        WITH bindings AS (
            SELECT item_id,code FROM asset_identifiers WHERE supplier='lcsc-cn'
            UNION
            SELECT item_id,code FROM asset_code_aliases WHERE namespace='lcsc-cn' AND item_id IS NOT NULL
        )
        SELECT bindings.item_id,bindings.code,p.metadata FROM bindings
        LEFT JOIN asset_supplier_products p USING(code)
        {where}
        ORDER BY bindings.code,bindings.item_id
    """, item_ids or ())


def supplier_data(db):
    by_item = {}
    for record in supplier_rows(db):
        data = json.loads(record["metadata"]) if record["metadata"] else {}
        by_item.setdefault(record["item_id"], {})[record["code"]] = data
    return by_item


def item_spec(item, products):
    local = passive_spec(item)
    if not products:
        return local
    specs = [passive_spec(item, product) for product in products.values()]
    if len(specs) == 1:
        return specs[0]
    # An older item may have several C codes. Only summarize consistent data.
    return specs[0] if all(spec == specs[0] for spec in specs) else None


def _group_identity(key):
    def canonical(value):
        if isinstance(value, Decimal):
            return format(value.normalize(), "f")
        if isinstance(value, tuple):
            return [canonical(part) for part in value]
        return value
    return hashlib.sha256(json.dumps(canonical(key), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:20]


def specification_groups(items, products):
    groups = {}
    for item in items:
        if not item["active"] or item["kind"] != "consumable" or item["tracking"] != "quantity":
            continue
        spec = item_spec(item, products.get(item["id"]))
        unit = piece_unit(item["unit"])
        complete = spec and all(value is not None and value != "" for value in spec[1][:3])
        key = (spec[:2], unit) if complete else (item["id"],)
        name = spec[2] if spec else item["specification"] or item["name"]
        group = groups.setdefault(key, {"id": _group_identity(key), "label": name, "unit": unit, "available": 0, "items": []})
        group["available"] += item["available"]
        group["items"].append({k: item[k] for k in ("id", "name", "specification", "available")})
    for group in groups.values():
        group["model_count"] = len(group["items"])
    return sorted(groups.values(), key=lambda group: group["label"].casefold())
