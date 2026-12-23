"""
Delivery configuration, menu item enrichment, and regular/VIP order pricing logic
for Aiara Bakery.
"""

from datetime import datetime, timedelta
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bakery_config as bakery_cfg

# --- CONFIGURABLE DELIVERY OPTION (Settings-driven; dormant automatically after Delivery Expires) ---
SPECIAL_DELIVERY_OPTION = "Delivery - Wednesday 12/23 (+$5)"
SPECIAL_DELIVERY_FEE = 5.00
SPECIAL_DELIVERY_EXPIRES_AT = datetime(2026, 12, 22, 0, 0, 0, tzinfo=bakery_cfg.NY_TZ)
DEFAULT_DELIVERY_NOTE = (
    "Delivery is available within 10 miles of Washington Waldorf School or Clarksburg, MD "
    "— either way it is a flat $5.00 added to your order."
)
DEFAULT_VIP_DELIVERY_NOTE = (
    "Delivery is available within 10 miles of Washington Waldorf School or Clarksburg, MD "
    "— included free for VIP subscribers."
)


def format_vip_delivery_label(option_label):
    """Strip any '(+$5)' / '($5.00)' fee suffix from a delivery option label for the VIP portal."""
    cleaned = re.sub(r"\s*\(\s*\+?\s*\$[\d.,]+\s*\)", "", str(option_label or "")).strip()
    return cleaned or "Delivery"


def _parse_delivery_expiry(expires_raw):
    """Parse an inclusive end date (MM/DD/YYYY, MM/DD/YY, or YYYY-MM-DD) into an exclusive next-midnight ET datetime."""
    dt = bakery_cfg.parse_sheet_date(expires_raw)
    return (dt + timedelta(days=1)) if dt else None


def get_delivery_config(settings=None, now_ny=None):
    """
    Resolve delivery settings from the Settings tab (falling back to built-in defaults):
    - Delivery Enabled: 'Yes' (active subject to Delivery Expires) or 'No'/'Off' (dormant)
    - Delivery Expires: inclusive end date in ET (e.g. '12/21/2026'); leave blank or 'Always' when Enabled='Yes' for full-time delivery
    - Delivery Option Label: dropdown text (default: 'Delivery - Wednesday 12/23 (+$5)')
    - Delivery Fee: flat fee in dollars for regular orders (default: 5.00; VIP portal delivery is $0)
    - Delivery Note: eligibility note shown above the Delivery Address input
    """
    cfg = settings or {}
    current = now_ny or datetime.now(bakery_cfg.NY_TZ)

    enabled_raw = str(cfg.get("Delivery Enabled", "")).strip().lower()
    expires_raw = str(cfg.get("Delivery Expires", "")).strip()
    option_label = str(cfg.get("Delivery Option Label", "")).strip() or SPECIAL_DELIVERY_OPTION
    note = str(cfg.get("Delivery Note", "")).strip() or DEFAULT_DELIVERY_NOTE
    vip_note_custom = str(cfg.get("VIP Delivery Note", "")).strip()
    if vip_note_custom:
        vip_note = vip_note_custom
    elif cfg.get("Delivery Note") and "$" not in str(cfg.get("Delivery Note")):
        vip_note = str(cfg.get("Delivery Note")).strip()
    else:
        vip_note = DEFAULT_VIP_DELIVERY_NOTE

    fee_raw = cfg.get("Delivery Fee", "")
    if str(fee_raw).strip() != "":
        try:
            fee = round(max(0.0, float(str(fee_raw).replace("$", "").replace(",", "").strip())), 2)
        except (ValueError, TypeError):
            fee = SPECIAL_DELIVERY_FEE
    else:
        fee = SPECIAL_DELIVERY_FEE

    if enabled_raw in ("no", "false", "off", "0", "disabled"):
        available = False
    elif enabled_raw in ("yes", "true", "on", "1", "active", "enabled"):
        if not expires_raw or expires_raw.lower() in ("always", "never", "none", "permanent", "full-time", "full time"):
            available = True
        else:
            expires_at = _parse_delivery_expiry(expires_raw)
            available = bool(expires_at and current < expires_at)
    elif expires_raw:
        if expires_raw.lower() in ("always", "never", "none", "permanent", "full-time", "full time"):
            available = True
        else:
            expires_at = _parse_delivery_expiry(expires_raw)
            available = bool(expires_at and current < expires_at)
    else:
        available = current < SPECIAL_DELIVERY_EXPIRES_AT

    return {
        "available": available,
        "option_label": option_label,
        "vip_option_label": format_vip_delivery_label(option_label),
        "fee": fee,
        "note": note,
        "vip_note": vip_note,
        "expires_raw": expires_raw,
    }


def is_special_delivery(logistics_choice, settings=None):
    """Return True when the customer selected the configurable delivery option."""
    clean = (logistics_choice or "").strip()
    if not clean:
        return False
    configured_label = str((settings or {}).get("Delivery Option Label", "")).strip()
    vip_configured_label = format_vip_delivery_label(configured_label) if configured_label else ""
    if clean in (SPECIAL_DELIVERY_OPTION, format_vip_delivery_label(SPECIAL_DELIVERY_OPTION)):
        return True
    if configured_label and clean in (configured_label, vip_configured_label):
        return True
    return bool(re.match(r"^(?:local\s+)?delivery\b", clean, re.IGNORECASE))


def is_special_delivery_available(now_ny=None, settings=None):
    """Return True while the configurable delivery option is active (not dormant/expired)."""
    return get_delivery_config(settings=settings, now_ny=now_ny)["available"]


def get_delivery_fee(logistics_choice, settings=None):
    """Return the configured flat delivery fee when the paid delivery option is selected."""
    if not is_special_delivery(logistics_choice, settings=settings):
        return 0.0
    return get_delivery_config(settings=settings)["fee"]


def resolve_photo_url(photo_value):
    """Normalize a Menu tab Photo cell into a safe web URL (bare filename -> /static/images/<file>)."""
    raw = str(photo_value or '').strip()
    if not raw:
        return ''
    if raw.startswith(('http://', 'https://', '/')):
        return raw
    safe_name = os.path.basename(raw)
    if not safe_name or safe_name in ('.', '..'):
        return ''
    return f'/static/images/{safe_name}'


def enrich_menu_items(items):
    """Attach normalized tasting_notes and photo_url fields to Menu records without mutating inputs."""
    enriched = []
    for item in items:
        copy = dict(item)
        copy['tasting_notes'] = str(item.get('Tasting Notes') or '').strip()
        copy['photo_url'] = resolve_photo_url(item.get('Photo') or item.get('Photo URL') or '')
        enriched.append(copy)
    return enriched


def parse_order_items(order_summary):
    """Parse an order_summary string (e.g. '2x Country Sourdough, 1x Brioche') into structured items."""
    if not order_summary:
        return []
    text = str(order_summary).strip()
    if not text:
        return []

    if re.search(r'(?:^|,\s*)\d+\s*x\s+', text, re.IGNORECASE):
        raw_parts = re.split(r',\s*(?=\d+\s*x\s+)', text, flags=re.IGNORECASE)
    else:
        raw_parts = text.split(',')

    items = []
    for part in raw_parts:
        cleaned = part.strip()
        if not cleaned:
            continue
        match = re.match(r'^(\d+)\s*x\s+(.+)$', cleaned, re.IGNORECASE)
        if match:
            qty, item_name = match.group(1), match.group(2).strip()
            items.append({"qty": qty, "name": item_name, "display": f"{qty}x {item_name}"})
        else:
            items.append({"qty": "", "name": cleaned, "display": cleaned})
    return items


def calculate_vip_order_pricing(order_summary, menu_items, delivery_fee=0.0):
    """
    Split a VIP portal order into:
    - 1 included subscription loaf per bake ($0, or +$4.00 upgrade if Multi-grain).
      When multiple loaves are selected, the VIP credit is applied to the single loaf
      giving the customer the highest savings (retail_price - upgrade_fee).
    - Additional loaves beyond the 1 included loaf: charged at full retail price.
    - Add-on items (Menu VIP='Add-on'): charged at full retail price with NO VIP discount.
    - Optional delivery fee (currently $0 on VIP portal).
    """
    menu_by_name = {
        str(m.get("Item Name", "")).strip().lower(): m
        for m in (menu_items or [])
        if m.get("Item Name")
    }
    parsed_items = parse_order_items(order_summary)
    loaf_units = []
    addon_items = []
    addon_total = 0.0

    for item in parsed_items:
        qty = int(item["qty"]) if str(item.get("qty", "")).isdigit() else 1
        menu_row = menu_by_name.get(item["name"].strip().lower())
        unit_price = bakery_cfg.parse_price(menu_row.get("Price", 0)) if menu_row else 0.0
        if menu_row and bakery_cfg.is_vip_addon_item(menu_row):
            line_total = round(unit_price * qty, 2)
            addon_total = round(addon_total + line_total, 2)
            addon_items.append({**item, "unit_price": unit_price, "line_total": line_total})
        else:
            is_mg = bakery_cfg.has_multigrain_upgrade(item["name"])
            for _ in range(max(1, qty)):
                loaf_units.append({
                    "name": item["name"],
                    "unit_price": unit_price,
                    "is_multigrain": is_mg,
                    "savings": round(unit_price - (bakery_cfg.MULTIGRAIN_UPGRADE_FEE if is_mg else 0.0), 2),
                })

    subscription_items = []
    extra_loaf_items = []
    extra_loaf_total = 0.0
    upgrade_fee = 0.0

    if loaf_units:
        best_idx = 0
        for idx in range(1, len(loaf_units)):
            if loaf_units[idx]["savings"] > loaf_units[best_idx]["savings"]:
                best_idx = idx
        included = loaf_units[best_idx]
        subscription_items.append({
            "qty": "1",
            "name": included["name"],
            "display": f"1x {included['name']}",
        })
        if included["is_multigrain"]:
            upgrade_fee = bakery_cfg.MULTIGRAIN_UPGRADE_FEE

        extra_grouped = {}
        extra_order = []
        for idx, unit in enumerate(loaf_units):
            if idx == best_idx:
                continue
            key = unit["name"].strip().lower()
            if key not in extra_grouped:
                extra_grouped[key] = {
                    "qty": 0,
                    "name": unit["name"],
                    "unit_price": unit["unit_price"],
                    "line_total": 0.0,
                }
                extra_order.append(key)
            extra_grouped[key]["qty"] += 1
            extra_grouped[key]["line_total"] = round(
                extra_grouped[key]["line_total"] + unit["unit_price"], 2
            )
            extra_loaf_total = round(extra_loaf_total + unit["unit_price"], 2)

        for key in extra_order:
            entry = extra_grouped[key]
            extra_loaf_items.append({
                "qty": str(entry["qty"]),
                "name": entry["name"],
                "display": f"{entry['qty']}x {entry['name']}",
                "unit_price": entry["unit_price"],
                "line_total": entry["line_total"],
            })

    delivery_fee_amt = round(max(0.0, float(delivery_fee or 0.0)), 2)
    total_due = round(addon_total + extra_loaf_total + upgrade_fee + delivery_fee_amt, 2)
    has_sub_loaf = len(subscription_items) > 0
    sub_summary = ", ".join(i["display"] for i in subscription_items)

    if has_sub_loaf and total_due == 0:
        order_total_label = "VIP Prepaid"
        payment_status = "Paid"
    elif has_sub_loaf and total_due > 0:
        order_total_label = f"VIP + ${total_due:.2f}"
        if (
            addon_total == 0
            and extra_loaf_total == 0
            and delivery_fee_amt == 0
            and upgrade_fee == bakery_cfg.MULTIGRAIN_UPGRADE_FEE
        ):
            payment_status = f"Paid (Pending ${int(bakery_cfg.MULTIGRAIN_UPGRADE_FEE)})"
        else:
            payment_status = f"Paid (Pending ${total_due:.2f})"
    else:
        order_total_label = f"${total_due:.2f}"
        payment_status = "Pending" if total_due > 0 else "Paid"

    return {
        "subscription_items": subscription_items,
        "extra_loaf_items": extra_loaf_items,
        "addon_items": addon_items,
        "has_subscription_loaf": has_sub_loaf,
        "subscription_summary": sub_summary,
        "extra_loaf_total": extra_loaf_total,
        "addon_total": addon_total,
        "upgrade_fee": upgrade_fee,
        "delivery_fee": delivery_fee_amt,
        "total_due": total_due,
        "order_total_label": order_total_label,
        "payment_status": payment_status,
    }


def calculate_regular_order_total(order_summary, menu_items, fallback_total="0.00", delivery_fee=0.0):
    """Recompute regular checkout order total server-side from Menu prices + optional delivery fee."""
    delivery_amt = round(max(0.0, float(delivery_fee or 0.0)), 2)
    fallback_amt = round(bakery_cfg.parse_price(fallback_total), 2)
    menu_by_name = {
        str(m.get("Item Name", "")).strip().lower(): bakery_cfg.parse_price(m.get("Price", 0))
        for m in (menu_items or [])
        if m.get("Item Name")
    }
    parsed = parse_order_items(order_summary)
    if not parsed or not menu_by_name:
        return max(fallback_amt, delivery_amt)
    computed = 0.0
    for item in parsed:
        key = item["name"].strip().lower()
        if key not in menu_by_name:
            return max(fallback_amt, delivery_amt)
        qty = int(item["qty"]) if str(item.get("qty", "")).isdigit() else 1
        computed = round(computed + menu_by_name[key] * qty, 2)
    return round(computed + delivery_amt, 2) if computed > 0 else max(fallback_amt, delivery_amt)
