from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import hashlib
import hmac
import html
import os
import secrets
import sys
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from flask import Flask, render_template, request, redirect, url_for, jsonify, send_from_directory
import gspread
from google.oauth2.service_account import Credentials

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import weekly_automation
import vip_auto_order

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static')
app = Flask(__name__, template_folder='../templates', static_folder=STATIC_DIR, static_url_path='/static')
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 86400

# --- SHARED BRAND & PAYMENT CONSTANTS ---
ZELLE_EMAIL = weekly_automation.ZELLE_EMAIL
SUPPORT_EMAIL = weekly_automation.OWNER_EMAIL
CLUB_NAME = weekly_automation.CLUB_NAME
VENMO_HANDLE = "@aiarabakery"
VENMO_URL = weekly_automation.VENMO_URL


@app.context_processor
def inject_brand_constants():
    return {
        "zelle_email": ZELLE_EMAIL,
        "support_email": SUPPORT_EMAIL,
        "club_name": CLUB_NAME,
        "venmo_handle": VENMO_HANDLE,
        "venmo_url": VENMO_URL,
    }


def _render_error(title, message, status_code=400, back_url="/", back_label="Back to Aiara Bakery"):
    return (
        render_template(
            "error.html",
            title=title,
            message=message,
            back_url=back_url,
            back_label=back_label,
        ),
        status_code,
    )

# --- CONFIGURABLE DELIVERY OPTION (Settings-driven; dormant automatically after Delivery Expires) ---
SPECIAL_DELIVERY_OPTION = "Delivery - Wednesday 12/23 (+$5)"
SPECIAL_DELIVERY_FEE = 5.00
SPECIAL_DELIVERY_EXPIRES_AT = datetime(2026, 12, 22, 0, 0, 0, tzinfo=ZoneInfo("America/New_York"))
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
    cleaned = str(expires_raw or "").strip()
    if not cleaned:
        return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(cleaned, fmt).replace(tzinfo=ZoneInfo("America/New_York"))
            return dt + timedelta(days=1)
        except ValueError:
            continue
    return None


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
    current = now_ny or datetime.now(ZoneInfo("America/New_York"))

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


def apply_special_delivery_context(settings, now_ny=None, is_vip=False):
    """Attach configurable delivery flags to template context only while active (dormant otherwise)."""
    cfg = get_delivery_config(settings=settings, now_ny=now_ny)
    active = is_special_delivery_available(now_ny=now_ny, settings=settings)
    settings['show_special_delivery'] = active
    if is_vip:
        settings['special_delivery_option'] = cfg['vip_option_label'] if active else ''
        settings['special_delivery_fee'] = 0.0
        settings['special_delivery_note'] = cfg['vip_note'] if active else ''
    else:
        settings['special_delivery_option'] = cfg['option_label'] if active else ''
        settings['special_delivery_fee'] = cfg['fee'] if active else 0.0
        settings['special_delivery_note'] = cfg['note'] if active else ''
    return settings


# --- LOGISTICS MAPPING ---
LOGISTICS_MAP = {
    'Clarksburg Resident (Pickup)': 'pickup_window',
    'Washington, DC 29th St NW': 'dc_pickup_window',
    'WWS (Pickup)': 'wws_pickup_window',
    '8001 Woodmont (Front desk delivery)': 'woodmont_window',
    SPECIAL_DELIVERY_OPTION: 'delivery_address',
}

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

_SHEET_CACHE = {"key": None, "spreadsheet": None, "expires_at": 0.0}
_SHEET_CACHE_TTL_SECONDS = 1500  # 25 minutes on warm serverless instances


def _reset_sheet_cache():
    """Clear the cached gspread spreadsheet handle (useful in tests or after credential rotation)."""
    _SHEET_CACHE["key"] = None
    _SHEET_CACHE["spreadsheet"] = None
    _SHEET_CACHE["expires_at"] = 0.0


def get_sheet():
    sa_json = os.environ.get('GOOGLE_SERVICE_ACCOUNT_JSON') or ''
    sheet_id = os.environ.get('GOOGLE_SHEET_ID') or ''
    cache_key = (sheet_id, hashlib.sha256(sa_json.encode('utf-8')).hexdigest())
    now_ts = time.time()
    if (
        _SHEET_CACHE["spreadsheet"] is not None
        and _SHEET_CACHE["key"] == cache_key
        and now_ts < _SHEET_CACHE["expires_at"]
    ):
        return _SHEET_CACHE["spreadsheet"]

    info = json.loads(sa_json)
    scope = ['https://www.googleapis.com/auth/spreadsheets']
    creds = Credentials.from_service_account_info(info, scopes=scope)
    client = gspread.authorize(creds)
    spreadsheet = client.open_by_key(sheet_id)
    _SHEET_CACHE["key"] = cache_key
    _SHEET_CACHE["spreadsheet"] = spreadsheet
    _SHEET_CACHE["expires_at"] = now_ts + _SHEET_CACHE_TTL_SECONDS
    return spreadsheet


def get_settings_dict(sheet=None):
    try:
        sheet = sheet or get_sheet()
        settings_sheet = sheet.worksheet("Settings")
        data = settings_sheet.get_all_records()
        return {item['Setting Name']: item['Value'] for item in data if item.get('Setting Name')}
    except Exception as e:
        print(f"Settings Error: {e}")
        return {}


def _parse_bake_dates(settings_dict):
    bake_date_str = str(settings_dict.get('Next Bake Date', '01/01/2099')).strip()
    bake_date_dt = None
    for fmt in ["%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"]:
        try:
            bake_date_dt = datetime.strptime(bake_date_str, fmt).replace(tzinfo=ZoneInfo('America/New_York'))
            break
        except ValueError:
            continue

    if not bake_date_dt:
        bake_date_dt = datetime.now(ZoneInfo('America/New_York')) + timedelta(days=7)

    deadline_dt = bake_date_dt - timedelta(days=2)
    deadline_dt = deadline_dt.replace(hour=20, minute=0)
    return bake_date_dt, deadline_dt, f"{deadline_dt.strftime('%B')} {deadline_dt.day} at 8:00 PM"


def get_bake_settings(settings_dict=None, sheet=None):
    try:
        if settings_dict is None:
            settings_dict = get_settings_dict(sheet=sheet)
        if not settings_dict:
            raise ValueError("Settings tab returned empty data")
        return _parse_bake_dates(settings_dict)
    except Exception as e:
        print(f"Settings Error: {e}")
        future = datetime.now(ZoneInfo('America/New_York')) + timedelta(days=2)
        return future, future, "Prior to Bake"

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

def has_multigrain_upgrade(order_summary):
    """Return True when the selection includes a Multi-grain upgrade item."""
    return "multi-grain" in (order_summary or "").lower()

VIP_ADDON_VALUES = {"add-on", "addon", "special", "extra"}

def is_vip_addon_item(item):
    """Return True when a Menu row is a full-price VIP Add-on (not included in subscription)."""
    return str(item.get("VIP", "")).strip().lower() in VIP_ADDON_VALUES

def _parse_float_price(value):
    try:
        return float(str(value or "0").replace("$", "").replace(",", "").strip())
    except (ValueError, TypeError):
        return 0.0

def calculate_vip_order_pricing(order_summary, menu_items, delivery_fee=0.0):
    """
    Split a VIP portal order into:
    - 1 included subscription loaf per bake ($0, or +$4.00 upgrade if Multi-grain).
      When multiple loaves are selected, the VIP credit is applied to the single loaf
      giving the customer the highest savings (retail_price - upgrade_fee).
    - Additional loaves beyond the 1 included loaf: charged at full retail price.
    - Add-on items (Menu VIP='Add-on'): charged at full retail price with NO VIP discount.
    - Optional one-off delivery fee (e.g. $5.00 for temporary 12/23 delivery).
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
        unit_price = _parse_float_price(menu_row.get("Price", 0)) if menu_row else 0.0
        if menu_row and is_vip_addon_item(menu_row):
            line_total = round(unit_price * qty, 2)
            addon_total = round(addon_total + line_total, 2)
            addon_items.append({**item, "unit_price": unit_price, "line_total": line_total})
        else:
            is_mg = has_multigrain_upgrade(item["name"])
            for _ in range(max(1, qty)):
                loaf_units.append({
                    "name": item["name"],
                    "unit_price": unit_price,
                    "is_multigrain": is_mg,
                    "savings": round(unit_price - (4.00 if is_mg else 0.0), 2),
                })

    subscription_items = []
    extra_loaf_items = []
    extra_loaf_total = 0.0
    upgrade_fee = 0.0

    if loaf_units:
        # Apply the 1 included VIP loaf credit to the loaf unit with highest customer savings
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
            upgrade_fee = 4.00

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
        if addon_total == 0 and extra_loaf_total == 0 and delivery_fee_amt == 0 and upgrade_fee == 4.00:
            payment_status = "Paid (Pending $4)"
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


GIFT_CARDS_TAB = "Gift Cards"
GIFT_CARD_LOG_TAB = "Gift Card Log"
GC_SUFFIX_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
GC_SUFFIX_LEN = 4
GC_SUFFIX_MIN_NUMBER = 11  # AB-001..AB-010 are legacy; AB-011+ include a 4-char security suffix


def normalize_gift_card_serial(raw_serial):
    """
    Normalize gift certificate codes:
    - Legacy format: 'ab-1', 'AB001', 'AB-001' -> 'AB-001'
    - Suffixed format (AB-011+): 'ab-11-7k4m', 'AB011 7K4M', 'AB-011-7K4M' -> 'AB-011-7K4M'
    """
    cleaned = re.sub(r"\s+", "", str(raw_serial or "").strip().upper())
    if not cleaned:
        return ""
    m_suf = re.match(r"^AB-?(\d+)-([A-Z0-9]{3,6})$", cleaned)
    if m_suf:
        return f"AB-{int(m_suf.group(1)):03d}-{m_suf.group(2)}"
    m_leg = re.match(r"^AB-?(\d+)$", cleaned)
    if m_leg:
        return f"AB-{int(m_leg.group(1)):03d}"
    return cleaned


def generate_security_suffix(length=GC_SUFFIX_LEN):
    """Generate a handwritten-friendly random alphanumeric suffix (no 0/O/1/I/L)."""
    return "".join(secrets.choice(GC_SUFFIX_ALPHABET) for _ in range(length))


def format_new_gift_card_serial(seq_num, suffix=None):
    """Format a new serial number (AB-011-XXXX for seq_num >= 11, AB-001..AB-010 otherwise)."""
    base = f"AB-{int(seq_num):03d}"
    if int(seq_num) >= GC_SUFFIX_MIN_NUMBER:
        code = suffix or generate_security_suffix()
        return f"{base}-{code}"
    return base


def get_turnstile_config():
    """Return (site_key, secret_key) if Cloudflare Turnstile is configured in environment variables."""
    site_key = (os.environ.get("TURNSTILE_SITE_KEY") or "").strip()
    secret_key = (os.environ.get("TURNSTILE_SECRET_KEY") or "").strip()
    return site_key, secret_key


def verify_turnstile_token(token, remote_ip=""):
    """Verify a Cloudflare Turnstile response token via Cloudflare's siteverify API."""
    _, secret_key = get_turnstile_config()
    if not secret_key or not token:
        return False
    payload = {"secret": secret_key, "response": str(token).strip()}
    if remote_ip:
        payload["remoteip"] = str(remote_ip).strip()
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        data=data,
        method="POST",
    )
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return bool(body.get("success"))
    except Exception as e:
        print(f"Turnstile Verify Error: {e}")
        return False


def _fallback_challenge_secret():
    seed = (
        os.environ.get("TURNSTILE_FALLBACK_SECRET")
        or os.environ.get("CRON_SECRET")
        or os.environ.get("GOOGLE_SHEET_ID")
        or "aiara-bakery-gc-fallback"
    )
    return hashlib.sha256(seed.encode("utf-8")).digest()


def make_fallback_challenge():
    """Create a stateless HMAC-signed human math challenge used if Turnstile keys are not yet configured."""
    a = secrets.randbelow(7) + 2
    b = secrets.randbelow(7) + 2
    ts = int(time.time())
    payload = f"{a}:{b}:{ts}"
    sig = hmac.new(_fallback_challenge_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return {"question": f"Quick human check: What is {a} + {b}?", "token": f"{payload}:{sig}"}


def verify_fallback_challenge(token, answer):
    """Verify the signed human check token (checks signature, 30-min expiry, and answer)."""
    try:
        parts = str(token or "").strip().split(":")
        if len(parts) != 4:
            return False
        a, b, ts_str, sig = parts
        payload = f"{a}:{b}:{ts_str}"
        expected = hmac.new(_fallback_challenge_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
        if not hmac.compare_digest(sig, expected):
            return False
        age = time.time() - int(ts_str)
        if age < 0 or age > 1800:
            return False
        if not app.testing and age < 1.0:
            return False
        return int(str(answer or "").strip()) == (int(a) + int(b))
    except Exception:
        return False


def verify_bot_protection(req):
    """Verify Cloudflare Turnstile when configured, or fall back to signed human check."""
    if req.form.get("website_url"):
        return False, "Invalid submission."
    site_key, secret_key = get_turnstile_config()
    if site_key and secret_key:
        token = (req.form.get("cf-turnstile-response") or "").strip()
        remote_ip = (req.headers.get("CF-Connecting-IP") or req.headers.get("X-Forwarded-For") or req.remote_addr or "").split(",")[0].strip()
        if not token or not verify_turnstile_token(token, remote_ip=remote_ip):
            return False, "Please complete the human verification check and try again."
        return True, ""
    # Fallback human check while Turnstile keys are not yet set in Vercel
    challenge_token = req.form.get("human_token", "")
    challenge_answer = req.form.get("human_answer", "")
    if not verify_fallback_challenge(challenge_token, challenge_answer):
        return False, "Please answer the quick human check question correctly and try again."
    return True, ""


def lookup_gift_card(sheet, raw_serial, gc_ws=None):
    """Look up a physical gift certificate on the persistent 'Gift Cards' tab."""
    serial = normalize_gift_card_serial(raw_serial)
    if not serial:
        return None
    try:
        ws = gc_ws or sheet.worksheet(GIFT_CARDS_TAB)
        rows = ws.get_all_records()
    except Exception:
        return None

    for idx, row in enumerate(rows, start=2):
        row_serial = normalize_gift_card_serial(row.get("Serial ID", ""))
        if row_serial and row_serial == serial:
            initial_val = _parse_float_price(row.get("Initial Value", 0))
            total_redeemed = _parse_float_price(row.get("Total Redeemed", 0))
            rem_raw = row.get("Remaining Balance", "")
            remaining = (
                _parse_float_price(rem_raw)
                if str(rem_raw).strip() != ""
                else max(0.0, round(initial_val - total_redeemed, 2))
            )
            status = str(row.get("Status", "")).strip()
            if not status:
                override = str(row.get("Manual Override", "")).strip()
                pay_status = str(row.get("Purchase Payment", "")).strip()
                if override:
                    status = override
                elif "pending" in pay_status.lower():
                    status = "Pending Payment"
                elif remaining <= 0:
                    status = "Redeemed"
                elif total_redeemed > 0:
                    status = "Partially Redeemed"
                else:
                    status = "Active"
            return {
                "row_number": idx,
                "serial_id": row_serial,
                "issue_date": str(row.get("Issue Date", "")).strip(),
                "purchaser_name": str(row.get("Purchaser Name", "")).strip(),
                "purchaser_contact": str(row.get("Purchaser Contact", "")).strip(),
                "recipient_name": str(row.get("Recipient Name", "")).strip(),
                "purchase_payment": str(row.get("Purchase Payment", "")).strip(),
                "initial_value": round(initial_val, 2),
                "total_redeemed": round(total_redeemed, 2),
                "remaining_balance": round(max(0.0, remaining), 2),
                "status": status,
                "last_used_date": str(row.get("Last Used Date", "")).strip(),
            }
    return None


def create_gift_card_purchase_rows(
    sheet,
    purchaser_name,
    purchaser_email,
    amount_each,
    quantity=1,
    recipient_name="",
    delivery_method="",
    notes="",
    timestamp=None,
):
    """
    Create 1..N pending Gift Cards rows (AB-011-XXXX+) without overwriting Row-1 BYROW formulas in H, I, K, L.
    Returns list of newly generated serial IDs.
    """
    ts = timestamp or datetime.now(ZoneInfo("America/New_York"))
    issue_date = ts.strftime("%m/%d/%Y")
    qty = max(1, min(10, int(quantity)))
    amt = round(float(amount_each), 2)

    gc_ws = sheet.worksheet(GIFT_CARDS_TAB)
    col_a = gc_ws.col_values(1) if hasattr(gc_ws, "col_values") else []

    max_num = 0
    for val in col_a[1:]:
        m = re.match(r"^AB-(\d+)", str(val or "").strip(), re.IGNORECASE)
        if m:
            max_num = max(max_num, int(m.group(1)))

    # Find first empty row >= 2 in Column A
    next_row = 2
    for idx in range(1, len(col_a)):
        if str(col_a[idx] or "").strip():
            next_row = idx + 2

    note_parts = []
    if delivery_method:
        note_parts.append(f"Delivery: {delivery_method}")
    if qty > 1:
        note_parts.append(f"Web batch ({qty} x ${amt:.2f})")
    else:
        note_parts.append("Web purchase")
    if notes:
        note_parts.append(notes.strip())
    note_text = " | ".join(note_parts)

    serials = []
    batch_payload = []
    for i in range(qty):
        serial = format_new_gift_card_serial(max_num + 1 + i)
        serials.append(serial)
        row_num = next_row + i
        row_a_to_g = [
            serial,
            issue_date,
            (purchaser_name or "").strip(),
            (purchaser_email or "").strip().lower(),
            (recipient_name or "").strip(),
            "Pending Payment",
            amt,
        ]
        batch_payload.append({"range": f"A{row_num}:G{row_num}", "values": [row_a_to_g]})
        batch_payload.append({"range": f"M{row_num}", "values": [[note_text]]})

    if hasattr(gc_ws, "batch_update"):
        gc_ws.batch_update(batch_payload, value_input_option="USER_ENTERED")
    else:
        for i, serial in enumerate(serials):
            row_num = next_row + i
            vals = batch_payload[i * 2]["values"][0]
            for c_idx, val in enumerate(vals, start=1):
                gc_ws.update_cell(row_num, c_idx, val)
            gc_ws.update_cell(row_num, 13, note_text)

    return serials


def apply_gift_card_to_order(
    sheet,
    raw_serial,
    order_total_float,
    customer_name,
    customer_email,
    timestamp,
    bake_date_str="",
):
    """
    Validate and redeem a gift certificate server-side for an order.
    Auto-registers the recipient's name on Gift Cards!E if it was previously blank.
    Never blocks the customer's order if invalid; returns structured payment fields for Orders!J:L.
    """
    serial = normalize_gift_card_serial(raw_serial)
    total_amt = round(max(0.0, float(order_total_float or 0.0)), 2)
    fallback = {
        "ok": False,
        "serial": serial,
        "applied": 0.0,
        "amount_due": total_amt,
        "balance_after": None,
        "payment_status": "Pending",
        "payment_method": "Venmo/Zelle",
        "gift_card_ref": "",
        "recipient_registered": False,
        "error": "",
    }
    if not serial:
        return fallback

    try:
        gc_ws = sheet.worksheet(GIFT_CARDS_TAB)
    except Exception:
        gc_ws = None

    card = lookup_gift_card(sheet, serial, gc_ws=gc_ws)
    if not card:
        fallback["error"] = f"Gift certificate {serial} was not found. Full balance is due via Venmo or Zelle."
        return fallback

    if card["status"].lower() not in ("active", "partially redeemed") or card["remaining_balance"] <= 0:
        fallback["error"] = (
            f"Gift certificate {serial} cannot be redeemed (Status: {card['status']}, "
            f"Balance: ${card['remaining_balance']:.2f}). Full balance is due via Venmo or Zelle."
        )
        return fallback

    applied = round(min(total_amt, card["remaining_balance"]), 2)
    amount_due = round(max(0.0, total_amt - applied), 2)
    balance_after = round(max(0.0, card["remaining_balance"] - applied), 2)
    ts_str = timestamp.strftime("%m/%d/%Y %H:%M:%S")
    order_ref = f"Orders!{ts_str}"

    log_ws = sheet.worksheet(GIFT_CARD_LOG_TAB)
    log_ws.append_row(
        [
            ts_str,
            card["serial_id"],
            "Redemption",
            (customer_name or "").strip(),
            (customer_email or "").strip().lower(),
            applied,
            total_amt,
            amount_due,
            str(bake_date_str or "").strip(),
            order_ref,
            balance_after,
            "Web Checkout",
        ],
        value_input_option="USER_ENTERED",
        table_range="A1:L1",
    )

    # Auto-register recipient on first use when Recipient Name (Col E) was left blank at issuance
    recipient_registered = False
    clean_customer_name = (customer_name or "").strip()
    if not card.get("recipient_name") and clean_customer_name and gc_ws is not None:
        try:
            gc_ws.update_cell(card["row_number"], 5, clean_customer_name)
            recipient_registered = True
        except Exception as reg_err:
            print(f"Gift Card Recipient Auto-Register Error: {reg_err}")

    if amount_due <= 0:
        payment_status = f"Paid (GC {card['serial_id']})"
        payment_method = "Gift Certificate"
    else:
        payment_status = f"GC {card['serial_id']} -${applied:.2f} (Pending ${amount_due:.2f})"
        payment_method = "Gift Certificate + Venmo/Zelle"

    return {
        "ok": True,
        "serial": card["serial_id"],
        "applied": applied,
        "amount_due": amount_due,
        "balance_after": balance_after,
        "payment_status": payment_status,
        "payment_method": payment_method,
        "gift_card_ref": f"{card['serial_id']} (-${applied:.2f})",
        "recipient_registered": recipient_registered,
        "error": "",
    }


def calculate_regular_order_total(order_summary, menu_items, fallback_total="0.00", delivery_fee=0.0):
    """Recompute regular checkout order total server-side from Menu prices + optional delivery fee."""
    delivery_amt = round(max(0.0, float(delivery_fee or 0.0)), 2)
    fallback_amt = round(_parse_float_price(fallback_total), 2)
    menu_by_name = {
        str(m.get("Item Name", "")).strip().lower(): _parse_float_price(m.get("Price", 0))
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

def format_currency(value, default="0.00"):
    """Format a currency amount safely to two decimal places."""
    if value is None:
        return default
    cleaned = str(value).strip().lstrip("$")
    try:
        return f"{float(cleaned):.2f}"
    except (ValueError, TypeError):
        return default

def build_receipt_rows_html(order_items):
    """Render parsed order items as email-safe HTML table rows."""
    if not order_items:
        return (
            '<tr><td colspan="2" style="padding:8px 0;color:#666;font-style:italic;">'
            'Order items recorded on file</td></tr>'
        )
    rows = []
    for item in order_items:
        safe_name = html.escape(item["name"])
        if item["qty"]:
            safe_qty = html.escape(item["qty"])
            rows.append(
                '<tr>'
                f'<td style="padding:8px 0;border-bottom:1px solid #ece4d8;color:#333;">{safe_name}</td>'
                f'<td style="padding:8px 0;border-bottom:1px solid #ece4d8;text-align:right;color:#5d4037;font-weight:bold;white-space:nowrap;">&times;{safe_qty}</td>'
                '</tr>'
            )
        else:
            rows.append(
                '<tr>'
                f'<td colspan="2" style="padding:8px 0;border-bottom:1px solid #ece4d8;color:#333;">{safe_name}</td>'
                '</tr>'
            )
    return "".join(rows)

def build_pickup_details_html(logistics="", logistics_details="", notes=""):
    """Render the customer's selected pickup/delivery option, window/address, and notes for email HTML."""
    clean_logistics = (logistics or "").strip()
    clean_window = (logistics_details or "").strip()
    if clean_window.upper() == "N/A" or clean_window.lower() == weekly_automation.PREORDER_DETAILS_MARKER.lower():
        clean_window = ""
    clean_notes = (notes or "").strip()

    if not any([clean_logistics, clean_window, clean_notes]):
        return ""

    delivery_selected = is_special_delivery(clean_logistics)
    heading = "Your Delivery Details" if delivery_selected else "Your Pickup Details"
    option_label = "Delivery Option" if delivery_selected else "Pickup Option"
    detail_label = "Delivery Address" if delivery_selected else "Window"

    lines = []
    if clean_logistics:
        lines.append(
            f'<p style="margin:0 0 6px 0;"><strong>{option_label}:</strong> {html.escape(clean_logistics)}</p>'
        )
    if clean_window:
        lines.append(
            f'<p style="margin:0 0 6px 0;"><strong>{detail_label}:</strong> {html.escape(clean_window)}</p>'
        )
    if clean_notes:
        safe_notes = html.escape(clean_notes).replace("\n", "<br>")
        lines.append(
            f'<p style="margin:0;"><strong>Notes:</strong> {safe_notes}</p>'
        )

    return (
        '<div style="background:#fdfaf5;padding:16px 20px;border-left:4px solid #d4a373;'
        'border-radius:4px;margin:20px 0;font-size:0.95em;color:#333;">'
        f'<h3 style="margin:0 0 10px 0;color:#5d4037;font-size:1.05em;">{heading}</h3>'
        + "".join(lines)
        + '</div>'
    )

def call_brevo_api(subject, recipient, html_content, timeout=8):
    """Send a transactional email via the unified Brevo v3 client with backup BCC and strict timeout."""
    api_key = (os.environ.get('BREVO_API_KEY') or '').strip()
    recipient_clean = (recipient or '').strip()
    if not api_key:
        print("Brevo Error: BREVO_API_KEY is not configured")
        return None
    if not recipient_clean:
        print("Brevo Error: recipient email is empty")
        return None
    backup_bcc = (os.environ.get('BACKUP_BCC_EMAIL', SUPPORT_EMAIL) or SUPPORT_EMAIL).strip()
    try:
        status, body = weekly_automation.send_transactional_email(
            subject,
            html_content,
            recipient=recipient_clean,
            api_key=api_key,
            bcc=backup_bcc,
            timeout=timeout,
        )
        if status and 200 <= status < 300:
            return status
        err_preview = json.dumps(body)[:500] if isinstance(body, dict) else str(body)[:500]
        print(f"Brevo HTTP Error ({status}) for {recipient_clean}: {err_preview}")
        return None
    except Exception as e:
        print(f"Brevo Error for {recipient_clean}: {e}")
        return None

def send_bakery_email(
    recipient,
    name=None,
    total="0.00",
    is_late=False,
    order_summary="",
    logistics="",
    logistics_details="",
    notes="",
    gc_serial="",
    gc_applied=0.0,
    gc_remaining=None,
    amount_due=None,
    gc_error="",
    delivery_fee=0.0,
    deadline_text=None,
):
    if not is_late and not deadline_text:
        _, _, deadline_text = get_bake_settings()
    formatted_total = format_currency(total)
    delivery_amt = round(max(0.0, float(delivery_fee or 0.0)), 2)
    gc_applied_amt = round(float(gc_applied or 0.0), 2)
    due_amt = round(float(amount_due), 2) if amount_due is not None else round(_parse_float_price(formatted_total), 2)
    formatted_due = f"{due_amt:.2f}"
    order_items = parse_order_items(order_summary)
    receipt_rows = build_receipt_rows_html(order_items)
    if delivery_amt > 0:
        receipt_rows += (
            '<tr>'
            '<td style="padding:8px 0;border-bottom:1px solid #ece4d8;color:#5d4037;">Delivery Fee</td>'
            f'<td style="padding:8px 0;border-bottom:1px solid #ece4d8;text-align:right;color:#5d4037;font-weight:bold;white-space:nowrap;">+${delivery_amt:.2f}</td>'
            '</tr>'
        )
    email_logistics_details = (
        "" if (is_late and not is_special_delivery(logistics)) else logistics_details
    )
    pickup_details_html = build_pickup_details_html(logistics, email_logistics_details, notes)
    safe_name = html.escape(name.strip()) if name else ""
    encoded_recipient = urllib.parse.quote((recipient or "").strip(), safe="")
    safe_serial = html.escape((gc_serial or "").strip())
    unsubscribe_url = f"https://aiarabakery.com/unsubscribe?email={encoded_recipient}"

    if is_late:
        subject = "🍞 Pre-Order Received (Next Week's Bake)"
        status_alert = '<div style="background:#fff5f5;border:1px solid #feb2b2;padding:15px;margin-bottom:20px;color:#9b2c2c;border-radius:4px;"><strong>Notice:</strong> Your loaf is secured for <strong>NEXT week\'s bake.</strong></div>'
        schedule_note_html = "<p>Next week's pickup schedule will be shared when the new menu drops.</p>"
    else:
        subject = "🍞 Aiara Bakery Order Received!"
        status_alert = "<p>We've received your order and added it to the bake list!</p>"
        schedule_note_html = f"<p>Orders close on {html.escape(deadline_text)}.</p>" if deadline_text else ""

    gc_error_html = ""
    if gc_error:
        gc_error_html = (
            '<div style="background:#fffbeb;border:1px solid #f6d58e;padding:14px 16px;margin:16px 0;'
            f'color:#92400e;border-radius:4px;font-size:0.92em;"><strong>Gift Certificate Note:</strong> {html.escape(gc_error)}</div>'
        )

    if gc_applied_amt > 0 and safe_serial:
        rem_line = (
            f'<tr><td style="padding:4px 0 0 0;color:#666;font-size:0.88em;">Remaining Card Balance ({safe_serial})</td>'
            f'<td style="padding:4px 0 0 0;text-align:right;color:#166534;font-weight:bold;font-size:0.88em;">${float(gc_remaining):.2f}</td></tr>'
            if gc_remaining is not None else ""
        )
        tfoot_html = f"""
            <tr>
                <td style="padding:10px 0 4px 0;color:#5d4037;">Order Total</td>
                <td style="padding:10px 0 4px 0;text-align:right;color:#5d4037;">${formatted_total}</td>
            </tr>
            <tr>
                <td style="padding:4px 0;color:#166534;">Gift Certificate ({safe_serial})</td>
                <td style="padding:4px 0;text-align:right;color:#166534;font-weight:bold;">-${gc_applied_amt:.2f}</td>
            </tr>
            <tr>
                <td style="padding:10px 0 0 0;border-top:1px solid #e6d5c3;font-weight:bold;color:#5d4037;">Balance Due</td>
                <td style="padding:10px 0 0 0;border-top:1px solid #e6d5c3;text-align:right;font-weight:bold;font-size:1.1em;color:#5d4037;">${formatted_due}</td>
            </tr>
            {rem_line}
        """
    else:
        tfoot_html = f"""
            <tr>
                <td style="padding:12px 0 0 0;font-weight:bold;color:#5d4037;">Total Due</td>
                <td style="padding:12px 0 0 0;text-align:right;font-weight:bold;font-size:1.1em;color:#5d4037;">${formatted_due}</td>
            </tr>
        """

    if gc_applied_amt > 0 and due_amt <= 0:
        rem_text = f" Remaining balance on <strong>{safe_serial}</strong>: <strong>${float(gc_remaining):.2f}</strong>." if gc_remaining is not None else ""
        payment_section_html = f"""
            <div style="background:#f0fdf4;padding:20px;border:1px solid #bbf7d0;border-left:4px solid #166534;margin:25px 0;color:#166534;border-radius:4px;">
                <h3 style="margin-top:0;color:#166534;">Paid in Full with Gift Certificate</h3>
                <p style="margin:0;">Applied <strong>${gc_applied_amt:.2f}</strong> from Gift Certificate <strong>{safe_serial}</strong> &mdash; no additional payment is due.{rem_text}</p>
            </div>
        """
    else:
        payment_section_html = f"""
            <div style="background:#f9f9f9;padding:20px;border-left:4px solid #008CFF;margin:25px 0;">
                <h3 style="margin-top:0;">Payment Instructions</h3>
                <p>{"Remaining Balance Due" if gc_applied_amt > 0 else "Total Due"}: <strong>${formatted_due}</strong>. Venmo to <strong>@aiarabakery</strong>.</p>
                <a href="{VENMO_URL}" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay ${formatted_due} with Venmo</a>
                <p style="margin-top:15px;font-size:0.85em;">No Venmo? Zelle: <strong>{ZELLE_EMAIL}</strong></p>
            </div>
        """

    html_content = f"""
        <html><body style="font-family:sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#d4a373;">Hello{"" if not safe_name else " " + safe_name}!</h2>
            {status_alert}
            {gc_error_html}
            <div style="background:#fdfaf5;padding:18px 20px;border:1px solid #e6d5c3;border-radius:6px;margin:20px 0;">
                <h3 style="margin:0 0 12px 0;color:#5d4037;font-size:1.05em;">Order Receipt</h3>
                <table role="presentation" style="width:100%;border-collapse:collapse;font-size:0.95em;">
                    <thead>
                        <tr>
                            <th style="text-align:left;padding:0 0 8px 0;border-bottom:2px solid #d4a373;color:#5d4037;">Item</th>
                            <th style="text-align:right;padding:0 0 8px 0;border-bottom:2px solid #d4a373;color:#5d4037;">Qty</th>
                        </tr>
                    </thead>
                    <tbody>
                        {receipt_rows}
                    </tbody>
                    <tfoot>
                        {tfoot_html}
                    </tfoot>
                </table>
            </div>
            {pickup_details_html}
            {payment_section_html}
            {schedule_note_html}
            <small style="color:#888;">Aiara Bakery | <a href="{unsubscribe_url}">Unsubscribe</a></small>
        </div></body></html>
    """
    call_brevo_api(subject, recipient, html_content)

def send_subscription_email(subject, recipient, name=None):
    safe_name = html.escape(name.strip()) if name else ""
    html_content = f"""
        <html><body style="font-family:'Lato',sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#d4a373;">Welcome to the {CLUB_NAME}{"" if not safe_name else ", " + safe_name}! 🍞</h2>
            <div style="background:#fdfaf5;padding:20px;border-left:4px solid #d4a373;margin:25px 0;">
                <h3 style="margin-top:0;color:#5d4037;">How the Billing Works</h3>
                <p>Subscriptions are $30/month. <strong>I'll send your first payment request email on the first of the month.</strong></p>
            </div>
            <p>Welcome to the club!</p>
        </div></body></html>
    """
    call_brevo_api(subject, recipient, html_content)

def send_vip_email(
    subject,
    recipient,
    name=None,
    order_summary="",
    logistics="",
    logistics_details="",
    notes="",
    intro_html=None,
    addon_total=0.0,
    extra_loaf_total=0.0,
    upgrade_fee=None,
    delivery_fee=0.0,
    total_due=None,
    has_subscription_loaf=True,
):
    safe_name = html.escape(name.strip()) if name else ""
    order_items = parse_order_items(order_summary)
    receipt_rows = build_receipt_rows_html(order_items)
    pickup_details_html = build_pickup_details_html(logistics, logistics_details, notes)
    has_premium = has_multigrain_upgrade(order_summary)
    addon_amt = float(addon_total or 0.0)
    extra_loaf_amt = float(extra_loaf_total or 0.0)
    upgrade_amt = float(upgrade_fee) if upgrade_fee is not None else (4.00 if has_premium else 0.0)
    delivery_amt = round(max(0.0, float(delivery_fee or 0.0)), 2)
    due_amt = float(total_due) if total_due is not None else round(addon_amt + extra_loaf_amt + upgrade_amt + delivery_amt, 2)
    if delivery_amt > 0:
        receipt_rows += (
            '<tr>'
            '<td style="padding:8px 0;border-bottom:1px solid #ece4d8;color:#5d4037;">Delivery Fee</td>'
            f'<td style="padding:8px 0;border-bottom:1px solid #ece4d8;text-align:right;color:#5d4037;font-weight:bold;white-space:nowrap;">+${delivery_amt:.2f}</td>'
            '</tr>'
        )
    intro_paragraph = intro_html or "Your VIP order for this week is locked in. We've added it to the bake list!"

    if has_subscription_loaf and due_amt == 0:
        status_cell_html = '<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#166534;">VIP Prepaid</td>'
        handoff_sentence = (
            "We'll deliver your order to the address listed above!"
            if is_special_delivery(logistics)
            else "We'll see you at pickup!"
        )
        upgrade_notice = f"""
            <div style="background:#fdfaf5;padding:15px;border-left:4px solid #d4a373;margin:20px 0;">
                <p style="margin:0;"><strong>Status:</strong> Your loaf is covered by your monthly VIP subscription &mdash; no additional payment is due. {handoff_sentence}</p>
            </div>
        """
    elif addon_amt > 0 or extra_loaf_amt > 0 or delivery_amt > 0:
        formatted_due = f"{due_amt:.2f}"
        status_label = f"VIP + ${formatted_due} Due" if has_subscription_loaf else f"${formatted_due} Due"
        status_cell_html = f'<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#9b2c2c;">{status_label}</td>'
        breakdown_parts = []
        if has_subscription_loaf and upgrade_amt > 0:
            breakdown_parts.append(f"Multi-grain VIP upgrade (${upgrade_amt:.2f})")
        elif has_subscription_loaf:
            breakdown_parts.append("Weekly loaf covered by VIP")
        if extra_loaf_amt > 0:
            breakdown_parts.append(f"Additional loaf(s) (${extra_loaf_amt:.2f}, retail price &mdash; 1 loaf/week included in VIP)")
        if addon_amt > 0:
            breakdown_parts.append(f"Holiday Add-on (${addon_amt:.2f}, full price &mdash; not included in subscription)")
        if delivery_amt > 0:
            breakdown_parts.append(f"Delivery (${delivery_amt:.2f})")
        breakdown_text = " + ".join(breakdown_parts)
        upgrade_notice = f"""
            <div style="background:#fff5f5;padding:18px;border:1px solid #feb2b2;border-left:4px solid #c53030;border-radius:4px;margin:20px 0;color:#9b2c2c;">
                <p style="margin:0 0 8px 0;"><strong>Payment Due Now: ${formatted_due}</strong></p>
                <p style="margin:0 0 10px 0;font-size:0.92em;">{breakdown_text}.</p>
                <p style="margin:0 0 12px 0;font-size:0.92em;">Please send <strong>${formatted_due}</strong> via Venmo to <strong>{VENMO_HANDLE}</strong> (or Zelle to <strong>{ZELLE_EMAIL}</strong>).</p>
                <a href="{VENMO_URL}" style="display:inline-block;background:#008CFF;color:#ffffff;padding:10px 20px;text-decoration:none;border-radius:4px;font-weight:bold;font-size:0.92em;">Pay ${formatted_due} with Venmo</a>
            </div>
        """
    else:
        formatted_due = f"{due_amt:.2f}"
        status_cell_html = f'<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#9b2c2c;">VIP + ${formatted_due} Upgrade</td>'
        upgrade_notice = f"""
            <div style="background:#fff5f5;padding:15px;border:1px solid #feb2b2;border-left:4px solid #c53030;border-radius:4px;margin:20px 0;color:#9b2c2c;">
                <p style="margin:0 0 8px 0;"><strong>Multi-grain Upgrade Fee (${formatted_due}):</strong> Your VIP subscription covers your weekly loaf, with a <strong>${formatted_due} upgrade fee</strong> for the Multi-grain selection.</p>
                <p style="margin:0;font-size:0.9em;">Please send ${formatted_due} via Venmo to <strong>{VENMO_HANDLE}</strong> (or Zelle to <strong>{ZELLE_EMAIL}</strong>).</p>
            </div>
        """

    html_content = f"""
        <html><body style="font-family:sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#d4a373;">Hello{"" if not safe_name else " " + safe_name}! 🍞</h2>
            <p>{intro_paragraph}</p>
            <div style="background:#fdfaf5;padding:18px 20px;border:1px solid #e6d5c3;border-radius:6px;margin:20px 0;">
                <h3 style="margin:0 0 12px 0;color:#5d4037;font-size:1.05em;">VIP Order Summary</h3>
                <table role="presentation" style="width:100%;border-collapse:collapse;font-size:0.95em;">
                    <thead>
                        <tr>
                            <th style="text-align:left;padding:0 0 8px 0;border-bottom:2px solid #d4a373;color:#5d4037;">Item</th>
                            <th style="text-align:right;padding:0 0 8px 0;border-bottom:2px solid #d4a373;color:#5d4037;">Qty</th>
                        </tr>
                    </thead>
                    <tbody>
                        {receipt_rows}
                    </tbody>
                    <tfoot>
                        <tr>
                            <td style="padding:12px 0 0 0;font-weight:bold;color:#5d4037;">Payment Status</td>
                            {status_cell_html}
                        </tr>
                    </tfoot>
                </table>
            </div>
            {pickup_details_html}
            {upgrade_notice}
            <p>Warmly, Greg</p>
        </div></body></html>
    """
    call_brevo_api(subject, recipient, html_content)

def send_monthly_billing_email(recipient, name):
    safe_name = html.escape((name or "VIP").strip())
    html_content = f"""
        <html><body style="font-family:'Lato',sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#5d4037;">It's Bread Month, {safe_name}! 🍞</h2>
            <p>It is the 1st of the month. Time to secure your spot for upcoming bakes.</p>
            <div style="background:#fdfaf5;padding:25px;border:1px solid #d4a373;text-align:center;margin:25px 0;">
                <h3 style="margin-top:0;">Monthly Dues: $30.00</h3>
                <a href="{VENMO_URL}" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay with Venmo</a>
            </div>
            <p style="font-size:0.9em;color:#666;">Reply to pause or pay via Zelle (<strong>{ZELLE_EMAIL}</strong>).</p>
        </div></body></html>
    """
    call_brevo_api("🍞 Action Required: Your Monthly VIP Bread Subscription", recipient, html_content)

@app.route('/')
def home():
    try:
        sheet = get_sheet()
        items = sheet.worksheet("Menu").get_all_records()
        visible_items = enrich_menu_items([i for i in items if i.get('Status') == 'Active'])
        settings = get_settings_dict(sheet)
        bake_dt, deadline_dt, deadline_text = get_bake_settings(settings_dict=settings)
        now_ny = datetime.now(ZoneInfo('America/New_York'))
        settings['Formatted Bake Date'] = f"{bake_dt.strftime('%B')} {bake_dt.day}"
        settings['Formatted Deadline'] = deadline_text
        time_until_deadline = deadline_dt - now_ny
        settings['is_closing_soon'] = timedelta(hours=0) < time_until_deadline <= timedelta(hours=6)
        apply_special_delivery_context(settings, now_ny)
        if now_ny > deadline_dt and str(settings.get('Store Status', '')).strip() != 'Closed':
            settings['Store Status'] = 'Pre-Order'
        is_pre_order = str(settings.get('Store Status', '')).strip().lower() == 'pre-order'
        for key, set_key in [('window_list', 'Pickup Windows'), ('dc_window_list', 'DC Pickup Windows'), 
                             ('wws_window_list', 'WWS (Pickup) Info'), ('woodmont_window_list', '8001 Woodmont (Front desk delivery)')]:
            if is_pre_order:
                settings[key] = []
            elif settings.get(set_key):
                settings[key] = [w.strip() for w in settings[set_key].split(',')]
        return render_template('index.html', items=visible_items, details=settings)
    except Exception as e:
        print(f"Home Page Error: {e}")
        return _render_error(
            "Temporarily Unavailable",
            "We're having a quick connection hiccup loading this week's menu. Please refresh in a moment or email greg@aiarabakery.com.",
            status_code=500,
        )

def ensure_bread_subscription_row(sheet, name, email, default_status="Pending"):
    """Append a new mid-month VIP subscriber to the bottom of Bread Subscriptions as Pending without shifting existing rows."""
    clean_email = (email or "").strip().lower()
    clean_name = (name or "").strip()
    if not clean_email:
        return False
    vip_sheet = sheet.worksheet("Bread Subscriptions")
    existing_emails = {str(v).strip().lower() for v in vip_sheet.col_values(2) if v}
    if clean_email in existing_emails:
        return False
    vip_sheet.append_row(
        [clean_name or clean_email, clean_email, default_status, ""],
        value_input_option="USER_ENTERED",
        table_range="A1:D1",
    )
    return True

@app.route('/submit', methods=['POST'])
def submit():
    try:
        if request.form.get('website_url'): return redirect(url_for('home'))
        name = (request.form.get('name') or '').strip()
        contact = (request.form.get('contact') or '').strip().lower()
        order_summary = (request.form.get('order_summary') or '').strip()
        logistics_choice = (request.form.get('logistics') or '').strip()
        if not name or not weekly_automation.EMAIL_RE.match(contact):
            return _render_error(
                "Missing Contact Details",
                "Please go back and enter your name and a valid email address.",
                status_code=400,
                back_url="/",
            )
        if not order_summary:
            return _render_error(
                "No Items Selected",
                "Please go back and select at least one bread or treat before submitting your order.",
                status_code=400,
                back_url="/",
            )
        if not logistics_choice:
            return _render_error(
                "Pickup or Delivery Option Required",
                "Please go back and choose a pickup or delivery option.",
                status_code=400,
                back_url="/",
            )

        submitted_total = format_currency(request.form.get('order_total', '0.00'))
        timestamp = datetime.now(ZoneInfo('America/New_York'))
        sheet = get_sheet()
        settings = get_settings_dict(sheet)
        store_status_lower = str(settings.get('Store Status', '')).strip().lower()
        if store_status_lower == 'closed':
            return _render_error(
                "Ordering Is Currently Closed",
                "The oven is resting and ordering is closed for this bake. Join our weekly menu list on the home page to hear when the next bake opens.",
                status_code=400,
                back_url="/",
            )
        _, deadline_dt, deadline_text = get_bake_settings(settings_dict=settings)
        is_late = (timestamp > deadline_dt) or (store_status_lower == 'pre-order')
        delivery_selected = is_special_delivery(logistics_choice, settings)
        delivery_fee = get_delivery_fee(logistics_choice, settings)
        if delivery_selected:
            logistics_details = (request.form.get('delivery_address', '') or '').strip()
            if not logistics_details:
                return _render_error(
                    "Delivery Address Required",
                    "Please go back and enter your delivery address.",
                    status_code=400,
                    back_url="/",
                )
        elif is_late:
            # Mark as pending next week's schedule so weekly-check automatically sends the pickup date/time once Open
            logistics_details = weekly_automation.PREORDER_DETAILS_MARKER
        else:
            field_key = LOGISTICS_MAP.get(logistics_choice)
            logistics_details = (request.form.get(field_key, 'N/A') if field_key else "N/A").strip() or "N/A"
        notes = (request.form.get('notes') or '').strip()
        is_subscribing = "Yes" if request.form.get('subscription') else "No"

        # Server-side order total check (protects gift card deductions and delivery fee against tampering)
        try:
            menu_items = sheet.worksheet("Menu").get_all_records()
        except Exception:
            menu_items = []
        order_total_float = calculate_regular_order_total(
            order_summary,
            menu_items,
            fallback_total=submitted_total,
            delivery_fee=delivery_fee,
        )
        order_total = f"{order_total_float:.2f}"

        raw_gc_code = (request.form.get('gift_card_code') or '').strip()
        gc_result = apply_gift_card_to_order(
            sheet,
            raw_gc_code,
            order_total_float,
            name,
            contact,
            timestamp,
            bake_date_str=str(settings.get('Next Bake Date', '')).strip(),
        )
        order_notes = notes
        if gc_result["error"]:
            gc_note_tag = f"[Gift Card {gc_result['serial']}: not applied - {gc_result['error']}]"
            order_notes = f"{notes} {gc_note_tag}".strip() if notes else gc_note_tag

        sheet.worksheet("Orders").append_row([
            timestamp.strftime("%m/%d/%Y %H:%M:%S"),
            name,
            contact,
            order_summary,
            logistics_choice,
            logistics_details,
            is_subscribing,
            order_notes,
            f"${order_total}",
            gc_result["payment_status"],
            gc_result["payment_method"],
            gc_result["gift_card_ref"],
        ], value_input_option='USER_ENTERED')
        
        if request.form.get('join_list') or is_subscribing == "Yes":
            sub_sheet = sheet.worksheet("Subscribers")
            existing_subs = {str(v).strip().lower() for v in sub_sheet.col_values(2) if v}
            if contact not in existing_subs:
                sub_sheet.append_row(
                    [timestamp.strftime("%m/%d/%Y %H:%M:%S"), contact, 'Active'],
                    value_input_option='USER_ENTERED',
                    table_range='A1:C1',
                )
            try:
                # Keep mid-month Pending signups on LIST_REGULAR only until activated on the 1st
                weekly_automation.upsert_brevo_subscriber(contact, list_ids=[weekly_automation.LIST_REGULAR], name=name)
            except Exception as be:
                print(f"Brevo Sync Error: {be}")

        if is_subscribing == "Yes":
            try:
                ensure_bread_subscription_row(sheet, name, contact, default_status="Pending")
            except Exception as ve:
                print(f"Bread Subscriptions Append Error: {ve}")

        send_bakery_email(
            contact,
            name,
            order_total,
            is_late=is_late,
            order_summary=order_summary,
            logistics=logistics_choice,
            logistics_details=logistics_details,
            notes=notes,
            gc_serial=gc_result["serial"] if gc_result["ok"] else "",
            gc_applied=gc_result["applied"],
            gc_remaining=gc_result["balance_after"],
            amount_due=gc_result["amount_due"],
            gc_error=gc_result["error"],
            delivery_fee=delivery_fee,
            deadline_text=deadline_text,
        )
        if is_subscribing == "Yes":
            send_subscription_email("Welcome to the VIP Roster!", contact, name)
        redirect_params = {
            'name': name,
            'total': order_total,
            'amount_due': f"{gc_result['amount_due']:.2f}",
            'delivery_fee': f"{delivery_fee:.2f}",
            'order_summary': order_summary,
            'logistics': logistics_choice,
            'logistics_details': logistics_details,
            'notes': notes,
            'is_late': is_late,
        }
        if not is_late and deadline_text:
            redirect_params['deadline_text'] = deadline_text
        if gc_result["ok"]:
            redirect_params['gc_serial'] = gc_result['serial']
            redirect_params['gc_applied'] = f"{gc_result['applied']:.2f}"
            redirect_params['gc_remaining'] = f"{gc_result['balance_after']:.2f}"
        elif gc_result["error"]:
            redirect_params['gc_error'] = gc_result['error']
        return redirect(url_for('success', **redirect_params))
    except Exception as e:
        print(f"Order Submit Error: {e}")
        return _render_error(
            "Unable to Submit Order",
            "Something went wrong while recording your order. Please try again in a moment or email greg@aiarabakery.com.",
            status_code=500,
            back_url="/",
        )

@app.route('/subscribe', methods=['POST'])
def subscribe():
    try:
        if request.form.get('website_url'): return redirect(url_for('home'))
        email = (request.form.get('email') or '').strip().lower()
        if not weekly_automation.EMAIL_RE.match(email):
            return _render_error(
                "Invalid Email Address",
                "Please go back and enter a valid email address to join our weekly menu list.",
                status_code=400,
                back_url="/",
            )
        sheet = get_sheet()
        sub_sheet = sheet.worksheet("Subscribers")
        existing_subs = {str(v).strip().lower() for v in sub_sheet.col_values(2) if v}
        if email not in existing_subs:
            sub_sheet.append_row(
                [datetime.now(ZoneInfo('America/New_York')).strftime("%m/%d/%Y %H:%M:%S"), email, 'Active'],
                value_input_option='USER_ENTERED',
                table_range='A1:C1',
            )
        try:
            weekly_automation.upsert_brevo_subscriber(email, list_ids=[weekly_automation.LIST_REGULAR])
        except Exception as be:
            print(f"Brevo Sync Error: {be}")
        return render_template('subscribe_success.html', email=email)
    except Exception as e:
        print(f"Subscribe Error: {e}")
        return _render_error(
            "Subscription Error",
            "We couldn't add your email right now. Please try again in a moment or email greg@aiarabakery.com.",
            status_code=500,
            back_url="/",
        )

@app.route('/unsubscribe', methods=['GET', 'POST'])
def unsubscribe():
    if request.method == 'POST':
        contact = (request.form.get('contact') or '').strip().lower()
        if contact:
            try:
                sheet = get_sheet()
                sub_sheet = sheet.worksheet("Subscribers")
                emails_col = sub_sheet.col_values(2)
                for idx, val in enumerate(emails_col, start=1):
                    if str(val).strip().lower() == contact:
                        sub_sheet.update_cell(idx, 3, 'Unsubscribed')
            except Exception as e:
                print(f"Sheet Unsubscribe Error: {e}")
            try:
                weekly_automation.unsubscribe_brevo_contact(contact)
            except Exception as be:
                print(f"Brevo Unsubscribe Error: {be}")
        return render_template('unsubscribe.html', email=contact, unsubscribed=True)
    prefill = (request.args.get('email') or '').strip().lower()
    return render_template('unsubscribe.html', email=prefill, unsubscribed=False)

@app.route('/Bread_Pile.jpg')
def bread_pile_image():
    return send_from_directory(os.path.join(STATIC_DIR, 'images'), 'bread-pile.jpg')

@app.route('/early-access')
def early_access():
    try:
        sheet = get_sheet()
        items = sheet.worksheet("Menu").get_all_records()
        visible_items = enrich_menu_items([i for i in items if i.get('Status') == 'Active'])
        settings = get_settings_dict(sheet)
        bake_dt, _, deadline_text = get_bake_settings(settings_dict=settings)
        now_ny = datetime.now(ZoneInfo('America/New_York'))
        settings['Formatted Bake Date'], settings['Formatted Deadline'], settings['Store Status'] = f"{bake_dt.strftime('%B')} {bake_dt.day}", deadline_text, 'Open'
        apply_special_delivery_context(settings, now_ny)
        for key, set_key in [('window_list', 'Pickup Windows'), ('dc_window_list', 'DC Pickup Windows'), 
                             ('wws_window_list', 'WWS (Pickup) Info'), ('woodmont_window_list', '8001 Woodmont (Front desk delivery)')]:
            if settings.get(set_key): settings[key] = [w.strip() for w in settings[set_key].split(',')]
        return render_template('index.html', items=visible_items, details=settings)
    except Exception as e:
        print(f"Early Access Error: {e}")
        return _render_error(
            "Temporarily Unavailable",
            "We're having a quick connection hiccup loading the early-access menu. Please refresh in a moment or email greg@aiarabakery.com.",
            status_code=500,
        )

@app.route('/vip')
def vip():
    try:
        sheet = get_sheet()
        all_active = enrich_menu_items([i for i in sheet.worksheet("Menu").get_all_records() if i.get('Status') == 'Active'])
        items = [i for i in all_active if str(i.get('VIP', '')).strip().lower() != 'no' and not is_vip_addon_item(i)]
        addon_items = [i for i in all_active if is_vip_addon_item(i)]
        settings = get_settings_dict(sheet)
        bake_dt, _, _ = get_bake_settings(settings_dict=settings)
        now_ny = datetime.now(ZoneInfo('America/New_York'))
        settings['Next Bake Date'] = f"{bake_dt.strftime('%B')} {bake_dt.day}"
        apply_special_delivery_context(settings, now_ny, is_vip=True)
        for key, set_key in [('window_list', 'Pickup Windows'), ('dc_window_list', 'DC Pickup Windows'), 
                             ('wws_window_list', 'WWS (Pickup) Info'), ('woodmont_window_list', '8001 Woodmont (Front desk delivery)')]:
            if settings.get(set_key): settings[key] = [w.strip() for w in settings[set_key].split(',')]
        return render_template('vip.html', items=items, addon_items=addon_items, details=settings)
    except Exception as e:
        print(f"VIP Page Error: {e}")
        return _render_error(
            "VIP Portal Temporarily Unavailable",
            "We're having a quick connection hiccup loading the VIP portal. Please refresh in a moment or email greg@aiarabakery.com.",
            status_code=500,
            back_url="/vip",
            back_label="Back to VIP Portal",
        )

@app.route('/vip-submit', methods=['POST'])
def vip_submit():
    try:
        if request.form.get('website_url'): return redirect(url_for('home'))
        name = (request.form.get('name') or '').strip()
        contact = (request.form.get('contact') or '').strip().lower()
        base_summary = (request.form.get('order_summary') or '').strip()
        logistics_choice = (request.form.get('logistics') or '').strip()
        if not name or not weekly_automation.EMAIL_RE.match(contact):
            return _render_error(
                "Missing Contact Details",
                "Please go back and enter your name and the email address associated with your VIP subscription.",
                status_code=400,
                back_url="/vip",
                back_label="Back to VIP Portal",
            )
        if not base_summary:
            return _render_error(
                "No Items Selected",
                "Please go back and select at least one loaf or add-on before submitting.",
                status_code=400,
                back_url="/vip",
                back_label="Back to VIP Portal",
            )
        if not logistics_choice:
            return _render_error(
                "Pickup or Delivery Option Required",
                "Please go back and choose a pickup or delivery option.",
                status_code=400,
                back_url="/vip",
                back_label="Back to VIP Portal",
            )

        timestamp, sheet = datetime.now(ZoneInfo('America/New_York')), get_sheet()
        settings = get_settings_dict(sheet)
        delivery_selected = is_special_delivery(logistics_choice, settings)
        delivery_fee = 0.0  # Delivery is complimentary on the VIP portal
        field_key = 'delivery_address' if delivery_selected else LOGISTICS_MAP.get(logistics_choice)
        logistics_details = (request.form.get(field_key, 'N/A') if field_key else 'N/A').strip()
        if delivery_selected and not logistics_details:
            return _render_error(
                "Delivery Address Required",
                "Please go back and enter your delivery address.",
                status_code=400,
                back_url="/vip",
                back_label="Back to VIP Portal",
            )
        menu_items = sheet.worksheet("Menu").get_all_records()
        pricing = calculate_vip_order_pricing(base_summary, menu_items, delivery_fee=delivery_fee)

        loaf_size = ""
        try:
            for row in sheet.worksheet("Bread Subscriptions").get_all_records():
                if str(row.get('Email', '')).strip().lower() == contact:
                    loaf_size = str(row.get('Size') or '').strip()
                    break
        except Exception as se:
            print(f"VIP Size Lookup Error: {se}")

        if pricing["has_subscription_loaf"] and loaf_size and f"({loaf_size})" not in base_summary:
            order_summary = f"{base_summary} ({loaf_size})"
        else:
            order_summary = base_summary
        notes = (request.form.get('notes') or '').strip()
        sheet.worksheet("Orders").append_row([
            timestamp.strftime("%m/%d/%Y %H:%M:%S"),
            name,
            contact,
            order_summary,
            logistics_choice,
            logistics_details,
            "Yes (VIP)",
            notes,
            pricing["order_total_label"],
            pricing["payment_status"],
        ], value_input_option='USER_ENTERED')

        # Record ONLY the subscription loaf (never one-off holiday add-ons or paid delivery) in Last Loaf tracker
        if pricing["has_subscription_loaf"] and pricing["subscription_summary"]:
            try:
                standing_logistics = "" if delivery_selected else logistics_choice
                vip_auto_order.record_vip_last_order(sheet, contact, pricing["subscription_summary"], standing_logistics)
            except Exception as loe:
                print(f"Last Loaf Tracker Error: {loe}")

        send_vip_email(
            "🍞 VIP Order Confirmed!",
            contact,
            name,
            order_summary=base_summary,
            logistics=logistics_choice,
            logistics_details=logistics_details,
            notes=notes,
            addon_total=pricing["addon_total"],
            extra_loaf_total=pricing["extra_loaf_total"],
            upgrade_fee=pricing["upgrade_fee"],
            delivery_fee=pricing["delivery_fee"],
            total_due=pricing["total_due"],
            has_subscription_loaf=pricing["has_subscription_loaf"],
        )
        return redirect(url_for(
            'vip_success',
            name=name,
            order_summary=base_summary,
            logistics=logistics_choice,
            logistics_details=logistics_details,
            notes=notes,
            addon_total=f"{pricing['addon_total']:.2f}",
            extra_loaf_total=f"{pricing['extra_loaf_total']:.2f}",
            upgrade_fee=f"{pricing['upgrade_fee']:.2f}",
            delivery_fee=f"{pricing['delivery_fee']:.2f}",
            total_due=f"{pricing['total_due']:.2f}",
            has_sub="1" if pricing["has_subscription_loaf"] else "0",
        ))
    except Exception as e:
        print(f"VIP Submit Error: {e}")
        return _render_error(
            "Unable to Lock In VIP Order",
            "Something went wrong while recording your VIP order. Please try again in a moment or email greg@aiarabakery.com.",
            status_code=500,
            back_url="/vip",
            back_label="Back to VIP Portal",
        )

@app.route('/tasks/monthly-billing-blast', methods=['GET', 'POST'])
def monthly_billing_blast():
    """Manual-only follow-up reminder for unpaid VIPs (no longer auto-triggered on the 1st)."""
    if not _is_authorized_task():
        return jsonify({"error": "Unauthorized"}), 401
    try:
        dry_run = request.args.get('dry_run', '').lower() in ('1', 'true', 'yes')
        sheet = get_sheet()
        subscribers = sheet.worksheet("Bread Subscriptions").get_all_records()
        reminded = []
        skipped_paid = []
        for sub in subscribers:
            email = str(sub.get('Email', '')).strip().lower()
            status = str(sub.get('Status', '')).strip().lower()
            if not email or status not in ('active', 'paused'):
                continue
            if weekly_automation.has_paid_for_month(sub.get('Last Date Paid', '')):
                skipped_paid.append(email)
                continue
            if not dry_run:
                send_monthly_billing_email(email, sub.get('Name', 'VIP'))
            reminded.append(email)
        return jsonify({
            "dry_run": dry_run,
            "reminded_count": len(reminded),
            "reminded": reminded,
            "skipped_paid": skipped_paid,
        }), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _is_authorized_task():
    secret = (os.environ.get('CRON_SECRET') or '').strip()
    if not secret:
        return False
    auth_header = request.headers.get('Authorization', '')
    token_param = request.args.get('token', '')
    return (
        hmac.compare_digest(auth_header, f'Bearer {secret}')
        or hmac.compare_digest(token_param, secret)
    )

@app.route('/tasks/weekly-check', methods=['GET', 'POST'])
def weekly_check():
    """Sync Sheets -> Brevo, run Flag-First bot audit, and draft/test weekly emails when Next Bake Date changes."""
    if not _is_authorized_task():
        return jsonify({"error": "Unauthorized"}), 401
    try:
        force = request.args.get('force', '').lower() in ('1', 'true', 'yes')
        sync_only = request.args.get('sync_only', '').lower() in ('1', 'true', 'yes')
        result = weekly_automation.run_weekly_pipeline(get_sheet(), force=force, sync_only=sync_only)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/tasks/sync-lists', methods=['GET', 'POST'])
def sync_lists():
    """Sync Google Sheets (Subscribers & Bread Subscriptions) -> Brevo Lists 2, 3, and 4."""
    if not _is_authorized_task():
        return jsonify({"error": "Unauthorized"}), 401
    try:
        result = weekly_automation.run_weekly_pipeline(get_sheet(), sync_only=True)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/tasks/vip-auto-order', methods=['GET', 'POST'])
def vip_auto_order_task():
    """Auto-order Last Loaf for Active VIPs 1 hour past the ordering deadline (Review Only by default until Settings['VIP Auto-Order Mode'] == 'Auto')."""
    if not _is_authorized_task():
        return jsonify({"error": "Unauthorized"}), 401
    try:
        force = request.args.get('force', '').lower() in ('1', 'true', 'yes')
        dry_run = request.args.get('dry_run', '').lower() in ('1', 'true', 'yes')
        live = request.args.get('live', '').lower() in ('1', 'true', 'yes')
        result = vip_auto_order.run_vip_auto_order(
            get_sheet(),
            send_vip_email,
            force=force,
            dry_run=dry_run,
            live=live,
        )
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/success')
def success():
    name = request.args.get('name', '')
    total = format_currency(request.args.get('total', '0.00'))
    amount_due_raw = request.args.get('amount_due')
    amount_due = format_currency(amount_due_raw if amount_due_raw is not None else total)
    amount_due_float = _parse_float_price(amount_due)
    gc_serial = request.args.get('gc_serial', '').strip().upper()
    gc_applied_float = _parse_float_price(request.args.get('gc_applied', '0'))
    gc_remaining_raw = request.args.get('gc_remaining')
    gc_remaining = format_currency(gc_remaining_raw) if gc_remaining_raw is not None and gc_remaining_raw != '' else None
    gc_error = request.args.get('gc_error', '').strip()
    order_summary = request.args.get('order_summary', '')
    order_items = parse_order_items(order_summary)
    logistics = request.args.get('logistics', '').strip()
    logistics_details = request.args.get('logistics_details', '').strip()
    delivery_fee_float = _parse_float_price(
        request.args.get('delivery_fee', f"{get_delivery_fee(logistics):.2f}")
    )
    is_delivery = is_special_delivery(logistics)
    notes = request.args.get('notes', '').strip()
    is_late = request.args.get('is_late') == 'True'
    if is_late and not is_delivery:
        logistics_details = ''
    deadline_text = (request.args.get('deadline_text') or '').strip() or None
    details = {}
    if not is_late and not deadline_text:
        details = get_settings_dict()
        deadline_text = _parse_bake_dates(details)[2] if details.get('Next Bake Date') else None
    return render_template(
        'success.html',
        name=name,
        total=total,
        amount_due=amount_due,
        amount_due_float=amount_due_float,
        delivery_fee=f"{delivery_fee_float:.2f}",
        delivery_fee_float=delivery_fee_float,
        is_delivery=is_delivery,
        gc_serial=gc_serial,
        gc_applied=f"{gc_applied_float:.2f}",
        gc_applied_float=gc_applied_float,
        gc_remaining=gc_remaining,
        gc_error=gc_error,
        order_summary=order_summary,
        order_items=order_items,
        logistics=logistics,
        logistics_details=logistics_details,
        notes=notes,
        is_late=is_late,
        details=details,
        deadline_text=deadline_text,
    )

@app.route('/vip-success')
def vip_success():
    name = request.args.get('name', '')
    order_summary = request.args.get('order_summary', '')
    order_items = parse_order_items(order_summary)
    logistics = request.args.get('logistics', '').strip()
    logistics_details = request.args.get('logistics_details', '').strip()
    notes = request.args.get('notes', '').strip()
    has_premium = has_multigrain_upgrade(order_summary)
    addon_total_float = _parse_float_price(request.args.get('addon_total', '0'))
    extra_loaf_total_float = _parse_float_price(request.args.get('extra_loaf_total', '0'))
    upgrade_fee_float = _parse_float_price(
        request.args.get('upgrade_fee', '4.00' if has_premium else '0')
    )
    delivery_fee_float = _parse_float_price(
        request.args.get('delivery_fee', '0.00')
    )
    is_delivery = is_special_delivery(logistics)
    total_due_arg = request.args.get('total_due')
    total_due_float = (
        _parse_float_price(total_due_arg)
        if total_due_arg is not None
        else round(addon_total_float + extra_loaf_total_float + upgrade_fee_float + delivery_fee_float, 2)
    )
    has_subscription_loaf = request.args.get('has_sub', '1') != '0'
    return render_template(
        'vip_success.html',
        name=name,
        order_summary=order_summary,
        order_items=order_items,
        logistics=logistics,
        logistics_details=logistics_details,
        is_delivery=is_delivery,
        notes=notes,
        has_premium=has_premium,
        addon_total=f"{addon_total_float:.2f}",
        addon_total_float=addon_total_float,
        extra_loaf_total=f"{extra_loaf_total_float:.2f}",
        extra_loaf_total_float=extra_loaf_total_float,
        upgrade_fee=f"{upgrade_fee_float:.2f}",
        upgrade_fee_float=upgrade_fee_float,
        delivery_fee=f"{delivery_fee_float:.2f}",
        delivery_fee_float=delivery_fee_float,
        total_due=f"{total_due_float:.2f}",
        total_due_float=total_due_float,
        has_subscription_loaf=has_subscription_loaf,
    )
    
@app.route('/join')
def join():
    """Standalone lightweight signup page for QR code scans."""
    return render_template('join.html')


def send_gift_card_purchase_email(
    recipient_email,
    purchaser_name,
    serials,
    amount_each,
    quantity,
    total_due,
    recipient_name="",
    delivery_method="",
    notes="",
):
    """Send confirmation email (auto-BCC'd to Greg) for an online gift certificate purchase."""
    safe_name = html.escape((purchaser_name or "").strip())
    safe_delivery = html.escape((delivery_method or "Pickup / Delivery TBD").strip())
    safe_recipient = html.escape((recipient_name or "To be registered on first use").strip())
    safe_notes = html.escape((notes or "").strip()).replace("\n", "<br>")
    serial_items_html = "".join(
        f'<li style="margin:4px 0;font-family:monospace;font-size:1.05em;"><strong>{html.escape(s)}</strong> (${amount_each:.2f})</li>'
        for s in serials
    )
    memo_hint = serials[0] if len(serials) == 1 else f"{serials[0]}..{serials[-1]}"
    notes_html = f'<p style="margin:6px 0 0 0;"><strong>Notes / Address:</strong> {safe_notes}</p>' if safe_notes else ""

    html_content = f"""
        <html><body style="font-family:sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#d4a373;">Thank you{"" if not safe_name else ", " + safe_name}! 🎁</h2>
            <p>We&rsquo;ve reserved your Aiara Bakery gift certificate{"s" if quantity > 1 else ""}. As soon as your payment arrives, {"they will" if quantity > 1 else "it will"} automatically activate for use at <strong>aiarabakery.com</strong>.</p>
            <div style="background:#fdfaf5;padding:18px 20px;border:1px solid #e6d5c3;border-radius:6px;margin:20px 0;">
                <h3 style="margin:0 0 10px 0;color:#5d4037;font-size:1.05em;">Gift Certificate Summary</h3>
                <ul style="margin:0 0 12px 0;padding-left:20px;color:#5d4037;">{serial_items_html}</ul>
                <p style="margin:0 0 6px 0;"><strong>Recipient:</strong> {safe_recipient}</p>
                <p style="margin:0 0 6px 0;"><strong>Handoff / Delivery:</strong> {safe_delivery}</p>
                {notes_html}
                <p style="margin:12px 0 0 0;padding-top:10px;border-top:1px solid #e6d5c3;font-weight:bold;color:#5d4037;font-size:1.08em;">Total Due: ${total_due:.2f}</p>
            </div>
            <div style="background:#f9f9f9;padding:20px;border-left:4px solid #008CFF;margin:25px 0;">
                <h3 style="margin-top:0;">Complete Payment to Activate</h3>
                <p style="margin:0 0 10px 0;">Please send <strong>${total_due:.2f}</strong> via Venmo (<strong>{VENMO_HANDLE}</strong>) or Zelle (<strong>{ZELLE_EMAIL}</strong>), and include <strong>{html.escape(memo_hint)}</strong> in the payment note so your certificate activates automatically.</p>
                <a href="{VENMO_URL}" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay ${total_due:.2f} with Venmo</a>
            </div>
            <p style="font-size:0.9em;color:#666;">Recipients don&rsquo;t need to be registered ahead of time&mdash;when they enter the code on their first bread order, the card automatically registers to them and tracks any remaining balance.</p>
            <p>Warmly,<br><strong>Greg</strong><br>Aiara Bakery</p>
        </div></body></html>
    """
    call_brevo_api("🎁 Aiara Bakery Gift Certificate Reserved!", recipient_email, html_content)


def _render_gift_card_page(
    active_tab="buy",
    result=None,
    lookup_error=None,
    serial_input="",
    purchase_result=None,
    purchase_error=None,
    purchase_form=None,
):
    site_key, secret_key = get_turnstile_config()
    turnstile_enabled = bool(site_key and secret_key)
    fallback_lookup = None if turnstile_enabled else make_fallback_challenge()
    fallback_purchase = None if turnstile_enabled else make_fallback_challenge()
    return render_template(
        'gift_card.html',
        active_tab=active_tab,
        result=result,
        lookup_error=lookup_error,
        serial_input=serial_input,
        purchase_result=purchase_result,
        purchase_error=purchase_error,
        purchase_form=purchase_form or {},
        turnstile_enabled=turnstile_enabled,
        turnstile_site_key=site_key,
        fallback_lookup=fallback_lookup,
        fallback_purchase=fallback_purchase,
    )


@app.route('/gift-card', methods=['GET', 'POST'])
def gift_card_lookup():
    """Standalone Gift Certificates page: Buy a Gift Certificate + Check Balance (Cloudflare Turnstile protected)."""
    default_tab = 'balance' if (request.args.get('tab') == 'balance' or request.args.get('serial')) else 'buy'
    serial_input = (request.form.get('serial') or request.args.get('serial') or '').strip()

    if request.method == 'POST':
        ok_bot, bot_err = verify_bot_protection(request)
        if not ok_bot:
            return _render_gift_card_page(
                active_tab='balance',
                lookup_error=bot_err,
                serial_input=serial_input,
            )

        serial = normalize_gift_card_serial(serial_input)
        if not serial:
            return _render_gift_card_page(
                active_tab='balance',
                lookup_error="Please enter your gift certificate code (for example, AB-001 or AB-011-7K4M).",
                serial_input=serial_input,
            )
        try:
            card = lookup_gift_card(get_sheet(), serial)
            if not card:
                return _render_gift_card_page(
                    active_tab='balance',
                    lookup_error="We couldn't find that certificate code. Double-check the code on your card or email greg@aiarabakery.com.",
                    serial_input=serial_input,
                )
            result = {
                "serial_id": card["serial_id"],
                "status": card["status"],
                "initial_value": f"{card['initial_value']:.2f}",
                "remaining_balance": f"{card['remaining_balance']:.2f}",
                "last_used_date": card["last_used_date"],
            }
            return _render_gift_card_page(
                active_tab='balance',
                result=result,
                serial_input=serial_input,
            )
        except Exception as e:
            print(f"Gift Card Lookup Error: {e}")
            return _render_gift_card_page(
                active_tab='balance',
                lookup_error="Unable to check balance right now. Please try again in a moment.",
                serial_input=serial_input,
            )

    return _render_gift_card_page(active_tab=default_tab, serial_input=serial_input)


@app.route('/gift-card/purchase', methods=['POST'])
def gift_card_purchase():
    """Reserve 1..10 new Gift Certificates (AB-011-XXXX+) as Pending Payment until Venmo/Zelle lands."""
    form_data = {
        "purchaser_name": (request.form.get("purchaser_name") or "").strip(),
        "purchaser_email": (request.form.get("purchaser_email") or "").strip().lower(),
        "recipient_name": (request.form.get("recipient_name") or "").strip(),
        "amount": (request.form.get("amount") or "25").strip(),
        "custom_amount": (request.form.get("custom_amount") or "").strip(),
        "quantity": (request.form.get("quantity") or "1").strip(),
        "delivery_method": (request.form.get("delivery_method") or "").strip(),
        "notes": (request.form.get("notes") or "").strip(),
    }

    ok_bot, bot_err = verify_bot_protection(request)
    if not ok_bot:
        return _render_gift_card_page(active_tab='buy', purchase_error=bot_err, purchase_form=form_data)

    if not form_data["purchaser_name"] or not form_data["purchaser_email"] or "@" not in form_data["purchaser_email"]:
        return _render_gift_card_page(
            active_tab='buy',
            purchase_error="Please enter your name and a valid email address.",
            purchase_form=form_data,
        )

    raw_amt = form_data["custom_amount"] if form_data["amount"] == "custom" else form_data["amount"]
    amount_each = round(_parse_float_price(raw_amt), 2)
    if amount_each < 10.0 or amount_each > 500.0:
        return _render_gift_card_page(
            active_tab='buy',
            purchase_error="Please choose a certificate amount between $10 and $500.",
            purchase_form=form_data,
        )

    try:
        quantity = int(form_data["quantity"])
    except (ValueError, TypeError):
        quantity = 1
    if quantity < 1 or quantity > 10:
        return _render_gift_card_page(
            active_tab='buy',
            purchase_error="Please choose between 1 and 10 certificates per order.",
            purchase_form=form_data,
        )

    total_due = round(amount_each * quantity, 2)
    try:
        sheet = get_sheet()
        serials = create_gift_card_purchase_rows(
            sheet,
            purchaser_name=form_data["purchaser_name"],
            purchaser_email=form_data["purchaser_email"],
            amount_each=amount_each,
            quantity=quantity,
            recipient_name=form_data["recipient_name"],
            delivery_method=form_data["delivery_method"],
            notes=form_data["notes"],
        )
        send_gift_card_purchase_email(
            recipient_email=form_data["purchaser_email"],
            purchaser_name=form_data["purchaser_name"],
            serials=serials,
            amount_each=amount_each,
            quantity=quantity,
            total_due=total_due,
            recipient_name=form_data["recipient_name"],
            delivery_method=form_data["delivery_method"],
            notes=form_data["notes"],
        )
        purchase_result = {
            "purchaser_name": form_data["purchaser_name"],
            "purchaser_email": form_data["purchaser_email"],
            "recipient_name": form_data["recipient_name"],
            "serials": serials,
            "memo_hint": serials[0] if len(serials) == 1 else f"{serials[0]}..{serials[-1]}",
            "amount_each": f"{amount_each:.2f}",
            "quantity": quantity,
            "total_due": f"{total_due:.2f}",
            "delivery_method": form_data["delivery_method"],
        }
        return _render_gift_card_page(active_tab='buy', purchase_result=purchase_result)
    except Exception as e:
        print(f"Gift Card Purchase Error: {e}")
        return _render_gift_card_page(
            active_tab='buy',
            purchase_error="Unable to reserve your gift certificate right now. Please try again or email greg@aiarabakery.com.",
            purchase_form=form_data,
        )
                         
index = app
