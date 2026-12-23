from datetime import datetime, timedelta
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.parse
import urllib.request
from flask import Flask, render_template, request, redirect, url_for, jsonify, send_from_directory
import gspread
from google.oauth2.service_account import Credentials

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bakery_config as bakery_cfg
import pricing as pricing_mod
import gift_cards as gc_mod
import emails as emails_mod
import weekly_automation
import vip_auto_order

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static')
app = Flask(__name__, template_folder='../templates', static_folder=STATIC_DIR, static_url_path='/static')
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 86400

# --- SHARED CONSTANTS & BACKWARDS-COMPATIBLE RE-EXPORTS ---
ZELLE_EMAIL = bakery_cfg.ZELLE_EMAIL
SUPPORT_EMAIL = bakery_cfg.SUPPORT_EMAIL
CLUB_NAME = bakery_cfg.CLUB_NAME
VENMO_HANDLE = bakery_cfg.VENMO_HANDLE
VENMO_URL = bakery_cfg.VENMO_URL

SPECIAL_DELIVERY_OPTION = pricing_mod.SPECIAL_DELIVERY_OPTION
SPECIAL_DELIVERY_FEE = pricing_mod.SPECIAL_DELIVERY_FEE
SPECIAL_DELIVERY_EXPIRES_AT = pricing_mod.SPECIAL_DELIVERY_EXPIRES_AT
DEFAULT_DELIVERY_NOTE = pricing_mod.DEFAULT_DELIVERY_NOTE
DEFAULT_VIP_DELIVERY_NOTE = pricing_mod.DEFAULT_VIP_DELIVERY_NOTE

format_vip_delivery_label = pricing_mod.format_vip_delivery_label
_parse_delivery_expiry = pricing_mod._parse_delivery_expiry
get_delivery_config = pricing_mod.get_delivery_config
is_special_delivery = pricing_mod.is_special_delivery
is_special_delivery_available = pricing_mod.is_special_delivery_available
get_delivery_fee = pricing_mod.get_delivery_fee
resolve_photo_url = pricing_mod.resolve_photo_url
enrich_menu_items = pricing_mod.enrich_menu_items
parse_order_items = pricing_mod.parse_order_items
calculate_vip_order_pricing = pricing_mod.calculate_vip_order_pricing
calculate_regular_order_total = pricing_mod.calculate_regular_order_total

GIFT_CARDS_TAB = gc_mod.GIFT_CARDS_TAB
GIFT_CARD_LOG_TAB = gc_mod.GIFT_CARD_LOG_TAB
GC_SUFFIX_ALPHABET = gc_mod.GC_SUFFIX_ALPHABET
GC_SUFFIX_LEN = gc_mod.GC_SUFFIX_LEN
GC_SUFFIX_MIN_NUMBER = gc_mod.GC_SUFFIX_MIN_NUMBER
normalize_gift_card_serial = gc_mod.normalize_gift_card_serial
generate_security_suffix = gc_mod.generate_security_suffix
format_new_gift_card_serial = gc_mod.format_new_gift_card_serial
lookup_gift_card = gc_mod.lookup_gift_card
create_gift_card_purchase_rows = gc_mod.create_gift_card_purchase_rows
apply_gift_card_to_order = gc_mod.apply_gift_card_to_order

build_receipt_rows_html = emails_mod.build_receipt_rows_html
build_pickup_details_html = emails_mod.build_pickup_details_html

has_multigrain_upgrade = bakery_cfg.has_multigrain_upgrade
VIP_ADDON_VALUES = set(bakery_cfg.VIP_ADDON_VALUES)
is_vip_addon_item = bakery_cfg.is_vip_addon_item
_parse_float_price = bakery_cfg.parse_price
format_currency = bakery_cfg.format_currency

# --- LOGISTICS MAPPING (derived from bakery_config.PICKUP_LOCATIONS) ---
LOGISTICS_MAP = {
    **bakery_cfg.LOGISTICS_FIELD_MAP,
    SPECIAL_DELIVERY_OPTION: 'delivery_address',
}


@app.context_processor
def inject_brand_constants():
    return {
        "zelle_email": ZELLE_EMAIL,
        "support_email": SUPPORT_EMAIL,
        "club_name": CLUB_NAME,
        "venmo_handle": VENMO_HANDLE,
        "venmo_url": VENMO_URL,
        "pickup_locations": bakery_cfg.PICKUP_LOCATIONS,
        "multigrain_upgrade_fee": bakery_cfg.MULTIGRAIN_UPGRADE_FEE,
        "vip_monthly_price": bakery_cfg.VIP_MONTHLY_PRICE,
    }


@app.before_request
def redirect_case_insensitive_vip():
    normalized = request.path.rstrip('/').lower()
    if normalized == '/vip' and request.path != '/vip':
        qs = request.query_string.decode('utf-8')
        target = f"/vip?{qs}" if qs else "/vip"
        return redirect(target, code=301)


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


# --- GOOGLE SHEETS CONNECTION & SETTINGS HELPERS ---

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
    bake_date_dt = bakery_cfg.parse_sheet_date(bake_date_str)
    if not bake_date_dt:
        bake_date_dt = datetime.now(bakery_cfg.NY_TZ) + timedelta(days=7)
    deadline_dt, deadline_text = bakery_cfg.compute_bake_deadline(bake_date_dt)
    return bake_date_dt, deadline_dt, deadline_text


def get_bake_settings(settings_dict=None, sheet=None):
    try:
        if settings_dict is None:
            settings_dict = get_settings_dict(sheet=sheet)
        if not settings_dict:
            raise ValueError("Settings tab returned empty data")
        return _parse_bake_dates(settings_dict)
    except Exception as e:
        print(f"Settings Error: {e}")
        future = datetime.now(bakery_cfg.NY_TZ) + timedelta(days=2)
        return future, future, "Prior to Bake"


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


def _load_storefront_data(is_vip=False, force_open=False):
    """Shared single-read loader for /, /early-access, and /vip."""
    sheet = get_sheet()
    all_active = enrich_menu_items(
        [i for i in sheet.worksheet("Menu").get_all_records() if i.get('Status') == 'Active']
    )
    settings = get_settings_dict(sheet)
    bake_dt, deadline_dt, deadline_text = get_bake_settings(settings_dict=settings)
    now_ny = datetime.now(bakery_cfg.NY_TZ)
    formatted_bake = f"{bake_dt.strftime('%B')} {bake_dt.day}"

    if is_vip:
        items = [i for i in all_active if str(i.get('VIP', '')).strip().lower() != 'no' and not is_vip_addon_item(i)]
        addon_items = [i for i in all_active if is_vip_addon_item(i)]
        settings['Next Bake Date'] = formatted_bake
        apply_special_delivery_context(settings, now_ny, is_vip=True)
        bakery_cfg.populate_pickup_windows(settings)
        return items, addon_items, settings

    settings['Formatted Bake Date'] = formatted_bake
    settings['Formatted Deadline'] = deadline_text
    if force_open:
        settings['Store Status'] = 'Open'
    else:
        time_until_deadline = deadline_dt - now_ny
        settings['is_closing_soon'] = timedelta(hours=0) < time_until_deadline <= timedelta(hours=6)
        if now_ny > deadline_dt and str(settings.get('Store Status', '')).strip() != 'Closed':
            settings['Store Status'] = 'Pre-Order'
    apply_special_delivery_context(settings, now_ny, is_vip=False)
    is_pre_order = str(settings.get('Store Status', '')).strip().lower() == 'pre-order'
    bakery_cfg.populate_pickup_windows(settings, hide_windows=is_pre_order)
    return all_active, [], settings


# --- BOT PROTECTION (CLOUDFLARE TURNSTILE + SIGNED FALLBACK) ---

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
        remote_ip = (
            req.headers.get("CF-Connecting-IP")
            or req.headers.get("X-Forwarded-For")
            or req.remote_addr
            or ""
        ).split(",")[0].strip()
        if not token or not verify_turnstile_token(token, remote_ip=remote_ip):
            return False, "Please complete the human verification check and try again."
        return True, ""
    challenge_token = req.form.get("human_token", "")
    challenge_answer = req.form.get("human_answer", "")
    if not verify_fallback_challenge(challenge_token, challenge_answer):
        return False, "Please answer the quick human check question correctly and try again."
    return True, ""


# --- TRANSACTIONAL EMAIL DISPATCH (UNIFIED BREVO CLIENT + api/emails.py) ---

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
    subject, html_content = emails_mod.build_bakery_email(
        recipient=recipient,
        name=name,
        total=total,
        is_late=is_late,
        order_summary=order_summary,
        logistics=logistics,
        logistics_details=logistics_details,
        notes=notes,
        gc_serial=gc_serial,
        gc_applied=gc_applied,
        gc_remaining=gc_remaining,
        amount_due=amount_due,
        gc_error=gc_error,
        delivery_fee=delivery_fee,
        deadline_text=deadline_text,
    )
    call_brevo_api(subject, recipient, html_content)


def send_subscription_email(subject, recipient, name=None):
    call_brevo_api(subject, recipient, emails_mod.build_subscription_email_html(name=name))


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
    html_content = emails_mod.build_vip_email_html(
        name=name,
        order_summary=order_summary,
        logistics=logistics,
        logistics_details=logistics_details,
        notes=notes,
        intro_html=intro_html,
        addon_total=addon_total,
        extra_loaf_total=extra_loaf_total,
        upgrade_fee=upgrade_fee,
        delivery_fee=delivery_fee,
        total_due=total_due,
        has_subscription_loaf=has_subscription_loaf,
    )
    call_brevo_api(subject, recipient, html_content)


def send_monthly_billing_email(recipient, name):
    call_brevo_api(
        "🍞 Action Required: Your Monthly VIP Bread Subscription",
        recipient,
        emails_mod.build_monthly_billing_email_html(name=name),
    )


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
    html_content = emails_mod.build_gift_card_purchase_email_html(
        purchaser_name=purchaser_name,
        serials=serials,
        amount_each=amount_each,
        quantity=quantity,
        total_due=total_due,
        recipient_name=recipient_name,
        delivery_method=delivery_method,
        notes=notes,
    )
    call_brevo_api("🎁 Aiara Bakery Gift Certificate Reserved!", recipient_email, html_content)


# --- STOREFRONT & VIP ROUTES ---

@app.route('/')
def home():
    try:
        visible_items, _, settings = _load_storefront_data(is_vip=False, force_open=False)
        return render_template('index.html', items=visible_items, details=settings)
    except Exception as e:
        print(f"Home Page Error: {e}")
        return _render_error(
            "Temporarily Unavailable",
            "We're having a quick connection hiccup loading this week's menu. Please refresh in a moment or email greg@aiarabakery.com.",
            status_code=500,
        )


@app.route('/early-access')
def early_access():
    try:
        visible_items, _, settings = _load_storefront_data(is_vip=False, force_open=True)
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
        items, addon_items, settings = _load_storefront_data(is_vip=True)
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


@app.route('/submit', methods=['POST'])
def submit():
    try:
        if request.form.get('website_url'):
            return redirect(url_for('home'))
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
        timestamp = datetime.now(bakery_cfg.NY_TZ)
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
            logistics_details = bakery_cfg.PREORDER_DETAILS_MARKER
        else:
            field_key = LOGISTICS_MAP.get(logistics_choice)
            logistics_details = (request.form.get(field_key, 'N/A') if field_key else "N/A").strip() or "N/A"
        notes = (request.form.get('notes') or '').strip()
        is_subscribing = "Yes" if request.form.get('subscription') else "No"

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


@app.route('/vip-submit', methods=['POST'])
def vip_submit():
    try:
        if request.form.get('website_url'):
            return redirect(url_for('home'))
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

        timestamp, sheet = datetime.now(bakery_cfg.NY_TZ), get_sheet()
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


@app.route('/subscribe', methods=['POST'])
def subscribe():
    try:
        if request.form.get('website_url'):
            return redirect(url_for('home'))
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
                [datetime.now(bakery_cfg.NY_TZ).strftime("%m/%d/%Y %H:%M:%S"), email, 'Active'],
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


# --- AUTOMATION / CRON TASK ROUTES ---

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
    """Auto-order Last Loaf for Active VIPs 1 hour past the ordering deadline."""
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


# --- CONFIRMATION, JOIN & GIFT CARD ROUTES ---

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
    elif bakery_cfg.is_placeholder_window(logistics_details):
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
    if bakery_cfg.is_placeholder_window(logistics_details):
        logistics_details = ''
    notes = request.args.get('notes', '').strip()
    has_premium = has_multigrain_upgrade(order_summary)
    addon_total_float = _parse_float_price(request.args.get('addon_total', '0'))
    extra_loaf_total_float = _parse_float_price(request.args.get('extra_loaf_total', '0'))
    upgrade_fee_float = _parse_float_price(
        request.args.get('upgrade_fee', f"{bakery_cfg.MULTIGRAIN_UPGRADE_FEE:.2f}" if has_premium else '0')
    )
    delivery_fee_float = _parse_float_price(request.args.get('delivery_fee', '0.00'))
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
