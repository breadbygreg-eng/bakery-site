from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import html
import os
import sys
import json
import re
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

# --- LOGISTICS MAPPING ---
LOGISTICS_MAP = {
    'Clarksburg Resident (Pickup)': 'pickup_window',
    'Washington, DC 29th St NW': 'dc_pickup_window',
    'WWS (Pickup)': 'wws_pickup_window',
    '8001 Woodmont (Front desk delivery)': 'woodmont_window'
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

def get_sheet():
    info = json.loads(os.environ.get('GOOGLE_SERVICE_ACCOUNT_JSON'))
    scope = ['https://www.googleapis.com/auth/spreadsheets']
    creds = Credentials.from_service_account_info(info, scopes=scope)
    client = gspread.authorize(creds)
    return client.open_by_key(os.environ.get('GOOGLE_SHEET_ID'))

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

def get_bake_settings():
    try:
        sheet = get_sheet()
        settings_sheet = sheet.worksheet("Settings")
        data = settings_sheet.get_all_records()
        settings_dict = {item['Setting Name']: item['Value'] for item in data if item.get('Setting Name')}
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

def calculate_vip_order_pricing(order_summary, menu_items):
    """
    Split a VIP portal order into subscription loaves vs full-price one-off add-ons.
    - Subscription loaves: covered by VIP ($0), except Multi-grain ($4.00 upgrade per loaf).
    - Add-on items (Menu VIP='Add-on'): charged at full retail price with NO VIP discount.
    """
    menu_by_name = {
        str(m.get("Item Name", "")).strip().lower(): m
        for m in (menu_items or [])
        if m.get("Item Name")
    }
    parsed_items = parse_order_items(order_summary)
    subscription_items = []
    addon_items = []
    addon_total = 0.0
    upgrade_fee = 0.0

    for item in parsed_items:
        qty = int(item["qty"]) if str(item.get("qty", "")).isdigit() else 1
        menu_row = menu_by_name.get(item["name"].strip().lower())
        if menu_row and is_vip_addon_item(menu_row):
            unit_price = _parse_float_price(menu_row.get("Price", 0))
            line_total = round(unit_price * qty, 2)
            addon_total = round(addon_total + line_total, 2)
            addon_items.append({**item, "unit_price": unit_price, "line_total": line_total})
        else:
            subscription_items.append(item)
            if has_multigrain_upgrade(item["name"]):
                upgrade_fee = round(upgrade_fee + (4.00 * qty), 2)

    total_due = round(addon_total + upgrade_fee, 2)
    has_sub_loaf = len(subscription_items) > 0
    sub_summary = ", ".join(i["display"] for i in subscription_items)

    if has_sub_loaf and total_due == 0:
        order_total_label = "VIP Prepaid"
        payment_status = "Paid"
    elif has_sub_loaf and total_due > 0:
        order_total_label = f"VIP + ${total_due:.2f}"
        if addon_total == 0 and upgrade_fee == 4.00:
            payment_status = "Paid (Pending $4)"
        else:
            payment_status = f"Paid (Pending ${total_due:.2f})"
    else:
        order_total_label = f"${total_due:.2f}"
        payment_status = "Pending" if total_due > 0 else "Paid"

    return {
        "subscription_items": subscription_items,
        "addon_items": addon_items,
        "has_subscription_loaf": has_sub_loaf,
        "subscription_summary": sub_summary,
        "addon_total": addon_total,
        "upgrade_fee": upgrade_fee,
        "total_due": total_due,
        "order_total_label": order_total_label,
        "payment_status": payment_status,
    }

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
    """Render the customer's selected pickup option, window, and notes for email HTML."""
    clean_logistics = (logistics or "").strip()
    clean_window = (logistics_details or "").strip()
    if clean_window.upper() == "N/A":
        clean_window = ""
    clean_notes = (notes or "").strip()

    if not any([clean_logistics, clean_window, clean_notes]):
        return ""

    lines = []
    if clean_logistics:
        lines.append(
            f'<p style="margin:0 0 6px 0;"><strong>Pickup Option:</strong> {html.escape(clean_logistics)}</p>'
        )
    if clean_window:
        lines.append(
            f'<p style="margin:0 0 6px 0;"><strong>Window:</strong> {html.escape(clean_window)}</p>'
        )
    if clean_notes:
        safe_notes = html.escape(clean_notes).replace("\n", "<br>")
        lines.append(
            f'<p style="margin:0;"><strong>Notes:</strong> {safe_notes}</p>'
        )

    return (
        '<div style="background:#fdfaf5;padding:16px 20px;border-left:4px solid #d4a373;'
        'border-radius:4px;margin:20px 0;font-size:0.95em;color:#333;">'
        '<h3 style="margin:0 0 10px 0;color:#5d4037;font-size:1.05em;">Your Pickup Details</h3>'
        + "".join(lines)
        + '</div>'
    )

def call_brevo_api(subject, recipient, html_content):
    """Refactored utility to handle Brevo API calls with backup BCC"""
    try:
        url = "https://api.brevo.com/v3/smtp/email"
        backup_bcc = (os.environ.get('BACKUP_BCC_EMAIL', 'greg@aiarabakery.com') or 'greg@aiarabakery.com').strip()
        recipient_clean = (recipient or '').strip()
        data = {
            "sender": {"name": "Aiara Bakery", "email": "greg@aiarabakery.com"},
            "to": [{"email": recipient_clean}],
            "subject": subject,
            "htmlContent": html_content
        }
        if backup_bcc and recipient_clean.lower() != backup_bcc.lower():
            data["bcc"] = [{"email": backup_bcc}]
        req = urllib.request.Request(url, data=json.dumps(data).encode('utf-8'), method='POST')
        req.add_header('api-key', os.environ.get('BREVO_API_KEY'))
        req.add_header('Content-Type', 'application/json')
        with urllib.request.urlopen(req) as response:
            return response.status
    except Exception as e:
        print(f"Brevo Error: {e}")
        return None

def send_bakery_email(recipient, name=None, total="0.00", is_late=False, order_summary="", logistics="", logistics_details="", notes=""):
    _, _, deadline_text = get_bake_settings()
    formatted_total = format_currency(total)
    order_items = parse_order_items(order_summary)
    receipt_rows = build_receipt_rows_html(order_items)
    pickup_details_html = build_pickup_details_html(logistics, logistics_details, notes)
    safe_name = html.escape(name.strip()) if name else ""
    safe_recipient = html.escape((recipient or "").strip())
    unsubscribe_url = f"https://aiarabakery.com/unsubscribe?email={safe_recipient}"

    if is_late:
        subject = "🍞 Pre-Order Received (Next Week's Bake)"
        status_alert = '<div style="background:#fff5f5;border:1px solid #feb2b2;padding:15px;margin-bottom:20px;color:#9b2c2c;border-radius:4px;"><strong>Notice:</strong> Your loaf is secured for <strong>NEXT week\'s bake.</strong></div>'
    else:
        subject = "🍞 Aiara Bakery Order Received!"
        status_alert = "<p>We've received your order and added it to the bake list!</p>"

    html_content = f"""
        <html><body style="font-family:sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#d4a373;">Hello{"" if not safe_name else " " + safe_name}!</h2>
            {status_alert}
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
                        <tr>
                            <td style="padding:12px 0 0 0;font-weight:bold;color:#5d4037;">Total Due</td>
                            <td style="padding:12px 0 0 0;text-align:right;font-weight:bold;font-size:1.1em;color:#5d4037;">${formatted_total}</td>
                        </tr>
                    </tfoot>
                </table>
            </div>
            {pickup_details_html}
            <div style="background:#f9f9f9;padding:20px;border-left:4px solid #008CFF;margin:25px 0;">
                <h3 style="margin-top:0;">Payment Instructions</h3>
                <p>Total Due: <strong>${formatted_total}</strong>. Venmo to <strong>@aiarabakery</strong>.</p>
                <a href="https://venmo.com/aiarabakery" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay with Venmo</a>
                <p style="margin-top:15px;font-size:0.85em;">No Venmo? Zelle: <strong>breadbygreg@gmail.com</strong></p>
            </div>
            <p>Orders close on {html.escape(deadline_text)}.</p>
            <small style="color:#888;">Aiara Bakery | <a href="{unsubscribe_url}">Unsubscribe</a></small>
        </div></body></html>
    """
    call_brevo_api(subject, recipient, html_content)

def send_subscription_email(subject, recipient, name=None):
    safe_name = html.escape(name.strip()) if name else ""
    html_content = f"""
        <html><body style="font-family:'Lato',sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#d4a373;">Welcome to the VIP Carb Club{"" if not safe_name else ", " + safe_name}! 🍞</h2>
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
    upgrade_fee=None,
    total_due=None,
    has_subscription_loaf=True,
):
    safe_name = html.escape(name.strip()) if name else ""
    order_items = parse_order_items(order_summary)
    receipt_rows = build_receipt_rows_html(order_items)
    pickup_details_html = build_pickup_details_html(logistics, logistics_details, notes)
    has_premium = has_multigrain_upgrade(order_summary)
    addon_amt = float(addon_total or 0.0)
    upgrade_amt = float(upgrade_fee) if upgrade_fee is not None else (4.00 if has_premium else 0.0)
    due_amt = float(total_due) if total_due is not None else round(addon_amt + upgrade_amt, 2)
    intro_paragraph = intro_html or "Your VIP order for this week is locked in. We've added it to the bake list!"

    if has_subscription_loaf and due_amt == 0:
        status_cell_html = '<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#166534;">VIP Prepaid</td>'
        upgrade_notice = """
            <div style="background:#fdfaf5;padding:15px;border-left:4px solid #d4a373;margin:20px 0;">
                <p style="margin:0;"><strong>Status:</strong> Your loaf is covered by your monthly VIP subscription &mdash; no additional payment is due. We'll see you at pickup!</p>
            </div>
        """
    elif addon_amt > 0:
        formatted_due = f"{due_amt:.2f}"
        formatted_addon = f"{addon_amt:.2f}"
        status_label = f"VIP + ${formatted_due} Due" if has_subscription_loaf else f"${formatted_due} Due"
        status_cell_html = f'<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#9b2c2c;">{status_label}</td>'
        breakdown_parts = []
        if has_subscription_loaf and upgrade_amt > 0:
            breakdown_parts.append(f"Multi-grain VIP upgrade (${upgrade_amt:.2f})")
        elif has_subscription_loaf:
            breakdown_parts.append("Weekly loaf covered by VIP")
        breakdown_parts.append(f"Holiday Add-on (${formatted_addon}, full price &mdash; not included in subscription)")
        breakdown_text = " + ".join(breakdown_parts)
        upgrade_notice = f"""
            <div style="background:#fff5f5;padding:18px;border:1px solid #feb2b2;border-left:4px solid #c53030;border-radius:4px;margin:20px 0;color:#9b2c2c;">
                <p style="margin:0 0 8px 0;"><strong>Payment Due Now: ${formatted_due}</strong></p>
                <p style="margin:0 0 10px 0;font-size:0.92em;">{breakdown_text}.</p>
                <p style="margin:0 0 12px 0;font-size:0.92em;">Please send <strong>${formatted_due}</strong> via Venmo to <strong>@aiarabakery</strong> (or Zelle to <strong>breadbygreg@gmail.com</strong>).</p>
                <a href="https://venmo.com/aiarabakery" style="display:inline-block;background:#008CFF;color:#ffffff;padding:10px 20px;text-decoration:none;border-radius:4px;font-weight:bold;font-size:0.92em;">Pay ${formatted_due} with Venmo</a>
            </div>
        """
    else:
        formatted_due = f"{due_amt:.2f}"
        status_cell_html = f'<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#9b2c2c;">VIP + ${formatted_due} Upgrade</td>'
        upgrade_notice = f"""
            <div style="background:#fff5f5;padding:15px;border:1px solid #feb2b2;border-left:4px solid #c53030;border-radius:4px;margin:20px 0;color:#9b2c2c;">
                <p style="margin:0 0 8px 0;"><strong>Multi-grain Upgrade Fee (${formatted_due}):</strong> Your VIP subscription covers your weekly loaf, with a <strong>${formatted_due} upgrade fee</strong> for the Multi-grain selection.</p>
                <p style="margin:0;font-size:0.9em;">Please send ${formatted_due} via Venmo to <strong>@aiarabakery</strong> (or Zelle to <strong>breadbygreg@gmail.com</strong>).</p>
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
    html_content = f"""
        <html><body style="font-family:'Lato',sans-serif;line-height:1.6;color:#333;">
        <div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">
            <h2 style="color:#5d4037;">It's Bread Month, {name}! 🍞</h2>
            <p>It is the 1st of the month. Time to secure your spot for upcoming bakes.</p>
            <div style="background:#fdfaf5;padding:25px;border:1px solid #d4a373;text-align:center;margin:25px 0;">
                <h3 style="margin-top:0;">Monthly Dues: $30.00</h3>
                <a href="https://venmo.com/aiarabakery" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay with Venmo</a>
            </div>
            <p style="font-size:0.9em;color:#666;">Reply to pause or pay via Zelle.</p>
        </div></body></html>
    """
    call_brevo_api("🍞 Action Required: Your Monthly VIP Bread Subscription", recipient, html_content)

@app.route('/')
def home():
    try:
        sheet = get_sheet()
        items = sheet.worksheet("Menu").get_all_records()
        visible_items = enrich_menu_items([i for i in items if i.get('Status') == 'Active'])
        settings = {i['Setting Name']: i['Value'] for i in sheet.worksheet("Settings").get_all_records() if i.get('Setting Name')}
        bake_dt, deadline_dt, deadline_text = get_bake_settings()
        now_ny = datetime.now(ZoneInfo('America/New_York'))
        settings['Formatted Bake Date'] = f"{bake_dt.strftime('%B')} {bake_dt.day}"
        settings['Formatted Deadline'] = deadline_text
        time_until_deadline = deadline_dt - now_ny
        settings['is_closing_soon'] = timedelta(hours=0) < time_until_deadline <= timedelta(hours=6)
        if now_ny > deadline_dt and settings.get('Store Status') != 'Closed':
            settings['Store Status'] = 'Pre-Order'
        for key, set_key in [('window_list', 'Pickup Windows'), ('dc_window_list', 'DC Pickup Windows'), 
                             ('wws_window_list', 'WWS (Pickup) Info'), ('woodmont_window_list', '8001 Woodmont (Front desk delivery)')]:
            if settings.get(set_key): settings[key] = [w.strip() for w in settings[set_key].split(',')]
        return render_template('index.html', items=visible_items, details=settings)
    except Exception as e: return f"Connection Error: {e}"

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
        name, contact = request.form.get('name'), request.form.get('contact').strip().lower()
        order_summary = request.form.get('order_summary', '')
        order_total = format_currency(request.form.get('order_total', '0.00'))
        timestamp = datetime.now(ZoneInfo('America/New_York'))
        _, deadline_dt, _ = get_bake_settings()
        is_late = timestamp > deadline_dt
        sheet = get_sheet()
        logistics_choice = request.form.get('logistics', '')
        field_key = LOGISTICS_MAP.get(logistics_choice)
        logistics_details = request.form.get(field_key, 'N/A') if field_key else "N/A"
        notes = (request.form.get('notes') or '').strip()
        is_subscribing = "Yes" if request.form.get('subscription') else "No"
        sheet.worksheet("Orders").append_row([
            timestamp.strftime("%m/%d/%Y %H:%M:%S"), name, contact, order_summary, 
            logistics_choice, logistics_details, is_subscribing, notes,
            f"${order_total}", "Pending"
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
        )
        if is_subscribing == "Yes":
            send_subscription_email("Welcome to the VIP Roster!", contact, name)
        return redirect(url_for(
            'success',
            name=name,
            total=order_total,
            order_summary=order_summary,
            logistics=logistics_choice,
            logistics_details=logistics_details,
            notes=notes,
            is_late=is_late,
        ))
    except Exception as e: return f"Error: {e}"

@app.route('/subscribe', methods=['POST'])
def subscribe():
    try:
        if request.form.get('website_url'): return redirect(url_for('home'))
        email = request.form.get('email').strip().lower()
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
    except: return redirect(url_for('home'))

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
        settings = {i['Setting Name']: i['Value'] for i in sheet.worksheet("Settings").get_all_records() if i.get('Setting Name')}
        bake_dt, _, deadline_text = get_bake_settings()
        settings['Formatted Bake Date'], settings['Formatted Deadline'], settings['Store Status'] = f"{bake_dt.strftime('%B')} {bake_dt.day}", deadline_text, 'Open'
        for key, set_key in [('window_list', 'Pickup Windows'), ('dc_window_list', 'DC Pickup Windows'), 
                             ('wws_window_list', 'WWS (Pickup) Info'), ('woodmont_window_list', '8001 Woodmont (Front desk delivery)')]:
            if settings.get(set_key): settings[key] = [w.strip() for w in settings[set_key].split(',')]
        return render_template('index.html', items=visible_items, details=settings)
    except Exception as e: return f"Error: {e}"

@app.route('/vip')
def vip():
    try:
        sheet = get_sheet()
        all_active = enrich_menu_items([i for i in sheet.worksheet("Menu").get_all_records() if i.get('Status') == 'Active'])
        items = [i for i in all_active if str(i.get('VIP', '')).strip().lower() != 'no' and not is_vip_addon_item(i)]
        addon_items = [i for i in all_active if is_vip_addon_item(i)]
        settings = {i['Setting Name']: i['Value'] for i in sheet.worksheet("Settings").get_all_records() if i.get('Setting Name')}
        bake_dt, _, _ = get_bake_settings()
        settings['Next Bake Date'] = f"{bake_dt.strftime('%B')} {bake_dt.day}"
        for key, set_key in [('window_list', 'Pickup Windows'), ('dc_window_list', 'DC Pickup Windows'), 
                             ('wws_window_list', 'WWS (Pickup) Info'), ('woodmont_window_list', '8001 Woodmont (Front desk delivery)')]:
            if settings.get(set_key): settings[key] = [w.strip() for w in settings[set_key].split(',')]
        return render_template('vip.html', items=items, addon_items=addon_items, details=settings)
    except Exception as e: return f"VIP Error: {e}"

@app.route('/vip-submit', methods=['POST'])
def vip_submit():
    try:
        if request.form.get('website_url'): return redirect(url_for('home'))
        name, contact = request.form.get('name'), request.form.get('contact').strip().lower()
        base_summary = request.form.get('order_summary', '')
        timestamp, sheet = datetime.now(ZoneInfo('America/New_York')), get_sheet()
        menu_items = sheet.worksheet("Menu").get_all_records()
        pricing = calculate_vip_order_pricing(base_summary, menu_items)

        loaf_size = "[SIZE UNKNOWN]"
        try:
            for row in sheet.worksheet("Bread Subscriptions").get_all_records():
                if str(row.get('Email', '')).strip().lower() == contact:
                    loaf_size = row.get('Size', loaf_size)
                    break
        except: pass

        order_summary = f"{base_summary} ({loaf_size})" if pricing["has_subscription_loaf"] else base_summary
        logistics_choice = request.form.get('logistics', '')
        field_key = LOGISTICS_MAP.get(logistics_choice)
        logistics_details = request.form.get(field_key, 'N/A') if field_key else 'N/A'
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

        # Record ONLY the subscription loaf (never one-off holiday add-ons) in Last Loaf tracker
        if pricing["has_subscription_loaf"] and pricing["subscription_summary"]:
            try:
                vip_auto_order.record_vip_last_order(sheet, contact, pricing["subscription_summary"], logistics_choice)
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
            upgrade_fee=pricing["upgrade_fee"],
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
            upgrade_fee=f"{pricing['upgrade_fee']:.2f}",
            total_due=f"{pricing['total_due']:.2f}",
            has_sub="1" if pricing["has_subscription_loaf"] else "0",
        ))
    except Exception as e: return f"Error: {e}"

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
    secret = os.environ.get('CRON_SECRET', '').strip()
    if not secret:
        return True
    auth_header = request.headers.get('Authorization', '')
    token_param = request.args.get('token', '')
    return auth_header == f'Bearer {secret}' or token_param == secret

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
    order_summary = request.args.get('order_summary', '')
    order_items = parse_order_items(order_summary)
    logistics = request.args.get('logistics', '').strip()
    logistics_details = request.args.get('logistics_details', '').strip()
    notes = request.args.get('notes', '').strip()
    is_late = request.args.get('is_late') == 'True'
    details = get_settings_dict()
    deadline_text = _parse_bake_dates(details)[2] if details.get('Next Bake Date') else None
    return render_template(
        'success.html',
        name=name,
        total=total,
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
    upgrade_fee_float = _parse_float_price(
        request.args.get('upgrade_fee', '4.00' if has_premium else '0')
    )
    total_due_arg = request.args.get('total_due')
    total_due_float = (
        _parse_float_price(total_due_arg)
        if total_due_arg is not None
        else round(addon_total_float + upgrade_fee_float, 2)
    )
    has_subscription_loaf = request.args.get('has_sub', '1') != '0'
    return render_template(
        'vip_success.html',
        name=name,
        order_summary=order_summary,
        order_items=order_items,
        logistics=logistics,
        logistics_details=logistics_details,
        notes=notes,
        has_premium=has_premium,
        addon_total=f"{addon_total_float:.2f}",
        addon_total_float=addon_total_float,
        upgrade_fee=f"{upgrade_fee_float:.2f}",
        upgrade_fee_float=upgrade_fee_float,
        total_due=f"{total_due_float:.2f}",
        total_due_float=total_due_float,
        has_subscription_loaf=has_subscription_loaf,
    )
    
@app.route('/join')
def join():
    """Standalone lightweight signup page for QR code scans."""
    return render_template('join.html')
                         
index = app
