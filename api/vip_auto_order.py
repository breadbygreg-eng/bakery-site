"""
VIP Bread Subscriber "Last Loaf" Tracker & 1-Hour Post-Deadline Auto-Order Engine.

- Tracks `Last Loaf` and `Last Delivery` columns on the `Bread Subscriptions` tab
  whenever a VIP submits an order (and automatically backfills from `Orders` if blank).
- At 1 hour past the weekly ordering deadline (e.g., 9:00 PM ET when orders close at 8:00 PM ET),
  checks every `Active` VIP subscriber:
  * If they already ordered during this bake cycle -> skipped.
  * If they did NOT order yet -> automatically places an order for their `Last Loaf`
    using their `Last Delivery` destination + THIS week's live pickup/delivery window,
    appends the row to `Orders`, sends them a confirmation email (BCC Greg),
    and sends Greg a concise summary email.
- Strictly deduplicated via `Last Auto-Order Bake Date` in `Settings` so it runs at most once per bake.
"""

from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo
import re

import weekly_automation as wa

NY_TZ = ZoneInfo("America/New_York")

# Maps Logistics option name -> Settings tab key for THIS week's pickup/delivery window
LOGISTICS_SETTING_KEYS = {
    "Clarksburg Resident (Pickup)": "Pickup Windows",
    "Washington, DC 29th St NW": "DC Pickup Windows",
    "WWS (Pickup)": "WWS (Pickup) Info",
    "8001 Woodmont (Front desk delivery)": "8001 Woodmont (Front desk delivery)",
}

COL_LAST_LOAF = "Last Loaf"
COL_LAST_DELIVERY = "Last Delivery"


def clean_loaf_summary(raw_summary):
    """Strip trailing '([SIZE UNKNOWN])' or empty parenthetical size artifacts from stored order summaries."""
    text = str(raw_summary or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s*\(\[SIZE UNKNOWN\]\)\s*$", "", text, flags=re.IGNORECASE).strip()
    return text


def parse_order_timestamp(ts_str):
    """Parse timestamps written to the Orders sheet into America/New_York datetimes."""
    raw = str(ts_str or "").strip()
    if not raw:
        return None
    formats = (
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%m/%d/%y %H:%M:%S",
        "%m/%d/%Y",
        "%m/%d/%y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    )
    for fmt in formats:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=NY_TZ)
        except ValueError:
            continue
    return None


def _get_row_email(row):
    for key in ("Email", "Contact", "email", "contact"):
        val = str(row.get(key) or "").strip().lower()
        if val and "@" in val:
            return val
    return ""


def _get_row_summary(row):
    for key in ("Order Summary", "Order", "Items", "Loaf", "Summary"):
        val = str(row.get(key) or "").strip()
        if val:
            return clean_loaf_summary(val)
    return ""


def _get_row_logistics(row):
    for key in ("Logistics", "Pickup Location", "Delivery", "Destination", "Location"):
        val = str(row.get(key) or "").strip()
        if val:
            return val
    return ""


def _get_row_logistics_details(row):
    for key in ("Logistics Details", "Window", "Pickup Window", "Details"):
        val = str(row.get(key) or "").strip()
        if val and val.upper() != "N/A":
            return val
    return ""


def _get_row_timestamp(row):
    for key in ("Timestamp", "Date", "Order Date", "Submitted"):
        val = row.get(key)
        if val:
            dt = parse_order_timestamp(val)
            if dt:
                return dt
    return None


def ensure_columns(ws, column_names):
    """
    Ensure each header in `column_names` exists in row 1 of `ws`.
    Appends any missing headers to the right without disturbing existing columns.
    Returns dict mapping header_name -> 1-based column index.
    """
    headers = ws.row_values(1)
    header_map = {str(h).strip(): idx for idx, h in enumerate(headers, start=1) if str(h).strip()}
    next_col = len(headers) + 1
    for name in column_names:
        if name not in header_map:
            ws.update_cell(1, next_col, name)
            header_map[name] = next_col
            next_col += 1
    return header_map


def record_vip_last_order(sheet, email, loaf_summary, logistics_choice):
    """
    Update `Last Loaf` and `Last Delivery` on `Bread Subscriptions` for `email`.
    Called immediately when a VIP submits an order via /vip-submit.
    """
    target_email = (email or "").strip().lower()
    clean_loaf = clean_loaf_summary(loaf_summary)
    clean_delivery = (logistics_choice or "").strip()
    if not target_email or not clean_loaf:
        return False

    ws = sheet.worksheet("Bread Subscriptions")
    header_map = ensure_columns(ws, [COL_LAST_LOAF, COL_LAST_DELIVERY])
    email_col = header_map.get("Email", 2)
    emails = ws.col_values(email_col)

    for row_idx, cell_val in enumerate(emails, start=1):
        if row_idx == 1:
            continue
        if str(cell_val).strip().lower() == target_email:
            ws.update_cell(row_idx, header_map[COL_LAST_LOAF], clean_loaf)
            if clean_delivery:
                ws.update_cell(row_idx, header_map[COL_LAST_DELIVERY], clean_delivery)
            return True
    return False


def find_latest_order_for_email(order_rows, email):
    """
    Scan `Orders` records newest-to-oldest for `email` and return
    {"loaf": ..., "logistics": ..., "logistics_details": ..., "timestamp": ...} or None.
    """
    target = (email or "").strip().lower()
    if not target:
        return None

    matches = []
    for idx, row in enumerate(order_rows):
        if _get_row_email(row) != target:
            continue
        loaf = _get_row_summary(row)
        if not loaf:
            continue
        ts = _get_row_timestamp(row)
        matches.append((ts or datetime.min.replace(tzinfo=NY_TZ), idx, {
            "loaf": loaf,
            "logistics": _get_row_logistics(row),
            "logistics_details": _get_row_logistics_details(row),
            "timestamp": ts,
        }))

    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]))
    return matches[-1][2]


def has_ordered_since(order_rows, email, cycle_start_dt):
    """Return True if `email` has an order row in `Orders` at or after `cycle_start_dt`."""
    target = (email or "").strip().lower()
    if not target:
        return False
    for row in order_rows:
        if _get_row_email(row) != target:
            continue
        ts = _get_row_timestamp(row)
        if ts and ts >= cycle_start_dt:
            return True
    return False


def resolve_current_delivery_window(logistics_choice, settings, fallback_window=""):
    """Look up THIS week's live pickup/delivery window in Settings for the VIP's last destination."""
    choice = (logistics_choice or "").strip()
    setting_key = LOGISTICS_SETTING_KEYS.get(choice)
    if setting_key:
        raw = str(settings.get(setting_key) or "").strip()
        if raw:
            # If multiple comma-separated windows exist, pick the first option cleanly
            windows = [w.strip() for w in raw.split(",") if w.strip()]
            if windows:
                return windows[0]
    return (fallback_window or "N/A").strip() or "N/A"


def check_menu_availability(loaf_summary, active_menu_names):
    """Return True if at least one active menu item matches the loaf summary (or if menu is empty)."""
    if not active_menu_names:
        return True
    lower_summary = (loaf_summary or "").lower()
    return any(name.lower() in lower_summary for name in active_menu_names if name)


def render_auto_order_summary_html(bake_date_str, auto_ordered, already_ordered, skipped_no_history, warnings):
    """Render concise HTML summary sent to Greg after VIP auto-orders execute."""
    if auto_ordered:
        auto_rows = "".join(
            f"<tr>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'><strong>{escape(r['name'])}</strong><br><small style='color:#666;'>{escape(r['email'])}</small></td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(r['loaf'])}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(r['logistics'] or 'N/A')}<br><small style='color:#666;'>{escape(r['logistics_details'] or '')}</small></td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(r['payment_status'])}</td>"
            f"</tr>"
            for r in auto_ordered
        )
        auto_section = f"""
            <table style="width:100%;border-collapse:collapse;font-size:0.9rem;margin-top:8px;">
                <thead>
                    <tr style="background:#fdfaf5;text-align:left;">
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Subscriber</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Auto-Ordered Loaf</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Delivery / Pickup</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Status</th>
                    </tr>
                </thead>
                <tbody>{auto_rows}</tbody>
            </table>
        """
    else:
        auto_section = "<p style='color:#27ae60;font-weight:bold;'>All active VIPs with a loaf on file had already ordered before the cutoff!</p>"

    already_html = (
        "<ul>" + "".join(f"<li>{escape(x['name'])} ({escape(x['email'])})</li>" for x in already_ordered) + "</ul>"
        if already_ordered else "<p style='color:#666;'>None</p>"
    )

    skipped_html = ""
    if skipped_no_history:
        items = "".join(f"<li><strong>{escape(x['name'])}</strong> ({escape(x['email'])}) &mdash; no previous loaf on file</li>" for x in skipped_no_history)
        skipped_html = f"""
            <h3 style="color:#c0392b;">Skipped (Action Needed &mdash; No Last Loaf on File)</h3>
            <ul>{items}</ul>
        """

    warning_html = ""
    if warnings:
        w_items = "".join(f"<li>{escape(w)}</li>" for w in warnings)
        warning_html = f"""
            <div style="background:#fffbeb;border:1px solid #f6e05e;border-left:4px solid #d69e2e;padding:12px 16px;margin-top:16px;border-radius:4px;">
                <strong>Heads Up:</strong>
                <ul style="margin:6px 0 0;padding-left:18px;">{w_items}</ul>
            </div>
        """

    return f"""<!DOCTYPE html>
<html>
<body style="font-family:Lato,Helvetica,Arial,sans-serif;color:#333;line-height:1.5;background:#f4f4f4;padding:20px;">
    <div style="max-width:680px;margin:0 auto;background:#fff;border-radius:8px;overflow:hidden;border:1px solid #ddd;">
        <div style="background:#5d4037;color:#fff;padding:20px 24px;border-bottom:4px solid #d4a373;">
            <h2 style="margin:0;">VIP Auto-Order Summary</h2>
            <p style="margin:6px 0 0;color:#d4a373;font-size:0.9rem;">Bake Date: {escape(bake_date_str)} &bull; 1 Hour Post-Deadline Run</p>
        </div>
        <div style="padding:24px;">
            <h3 style="color:#5d4037;margin-top:0;">Auto-Ordered ({len(auto_ordered)})</h3>
            {auto_section}
            {warning_html}
            {skipped_html}
            <h3 style="color:#5d4037;">Already Ordered Before Cutoff ({len(already_ordered)})</h3>
            {already_html}
        </div>
    </div>
</body>
</html>"""


def run_vip_auto_order(sheet, send_vip_email_fn, now_ny=None, force=False, dry_run=False, api_key=None):
    """
    Check Active VIPs at 1 hour past the ordering deadline and auto-order their Last Loaf
    with their Last Delivery destination (+ this week's live window) if they haven't ordered yet.
    """
    now = now_ny or datetime.now(NY_TZ)
    settings_ws = sheet.worksheet("Settings")
    settings_records = settings_ws.get_all_records()
    settings = {
        str(r["Setting Name"]).strip(): r["Value"]
        for r in settings_records
        if r.get("Setting Name")
    }

    next_bake_raw = str(settings.get("Next Bake Date", "")).strip()
    last_auto_raw = str(settings.get("Last Auto-Order Bake Date", "")).strip()
    store_status = str(settings.get("Store Status", "")).strip()

    if not next_bake_raw:
        return {"action": "skipped", "reason": "Next Bake Date is empty"}

    bake_dt = wa.parse_bake_date(next_bake_raw)
    if not bake_dt:
        return {"action": "error", "reason": f"Could not parse Next Bake Date '{next_bake_raw}'"}

    deadline_dt = (bake_dt - timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    auto_order_at = deadline_dt + timedelta(hours=1)
    bake_end_dt = (bake_dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    if not force:
        if store_status.lower() == "closed":
            return {"action": "skipped", "reason": "Store Status is Closed"}
        if last_auto_raw == next_bake_raw:
            return {"action": "skipped", "reason": f"Auto-orders already processed for {next_bake_raw}"}
        if now < auto_order_at:
            return {
                "action": "skipped",
                "reason": f"Waiting until 1 hour past deadline ({auto_order_at.strftime('%m/%d/%Y %I:%M %p %Z')})",
                "auto_order_at": auto_order_at.isoformat(),
            }
        if now >= bake_end_dt:
            return {
                "action": "skipped",
                "reason": f"Bake date {next_bake_raw} has already passed; waiting for Next Bake Date update",
            }

    # Determine start of the current ordering cycle
    current_start_dt = wa.parse_bake_date(settings.get("Current Bake Start", ""))
    if current_start_dt and current_start_dt < deadline_dt:
        cycle_start_dt = current_start_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        cycle_start_dt = (bake_dt - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)

    subs_ws = sheet.worksheet("Bread Subscriptions")
    orders_ws = sheet.worksheet("Orders")
    subs_records = subs_ws.get_all_records()
    order_records = orders_ws.get_all_records()

    active_menu_names = []
    try:
        menu_records = sheet.worksheet("Menu").get_all_records()
        active_menu_names = [
            str(m.get("Item Name", "")).strip()
            for m in menu_records
            if str(m.get("Status", "")).strip() == "Active"
        ]
    except Exception:
        pass

    header_map = {}
    if not dry_run:
        header_map = ensure_columns(subs_ws, [COL_LAST_LOAF, COL_LAST_DELIVERY])

    auto_ordered = []
    already_ordered = []
    skipped_no_history = []
    warnings = []
    bake_long = wa.format_long_date(bake_dt)
    bake_short = wa.format_short_date(bake_dt)

    for row_idx, sub in enumerate(subs_records, start=2):
        status = str(sub.get("Status", "")).strip().lower()
        email = str(sub.get("Email", "")).strip().lower()
        name = str(sub.get("Name", "")).strip() or "VIP"
        if status != "active" or not email:
            continue

        # Backfill Last Loaf & Last Delivery from Orders if missing
        last_loaf = clean_loaf_summary(sub.get(COL_LAST_LOAF, ""))
        last_delivery = str(sub.get(COL_LAST_DELIVERY, "")).strip()
        latest_order = None

        if not last_loaf or not last_delivery:
            latest_order = find_latest_order_for_email(order_records, email)
            if latest_order:
                if not last_loaf and latest_order["loaf"]:
                    last_loaf = latest_order["loaf"]
                    if not dry_run and COL_LAST_LOAF in header_map:
                        subs_ws.update_cell(row_idx, header_map[COL_LAST_LOAF], last_loaf)
                if not last_delivery and latest_order["logistics"]:
                    last_delivery = latest_order["logistics"]
                    if not dry_run and COL_LAST_DELIVERY in header_map:
                        subs_ws.update_cell(row_idx, header_map[COL_LAST_DELIVERY], last_delivery)

        if has_ordered_since(order_records, email, cycle_start_dt):
            already_ordered.append({"name": name, "email": email})
            continue

        if not last_loaf:
            skipped_no_history.append({"name": name, "email": email})
            continue

        fallback_window = latest_order["logistics_details"] if latest_order else ""
        logistics_details = resolve_current_delivery_window(last_delivery, settings, fallback_window=fallback_window)

        loaf_size = str(sub.get("Size", "")).strip()
        sheet_summary = f"{last_loaf} ({loaf_size})" if loaf_size and f"({loaf_size})" not in last_loaf else last_loaf
        has_mg = "multi-grain" in last_loaf.lower()
        payment_status = "Paid (Pending $4)" if has_mg else "Paid"

        if not check_menu_availability(last_loaf, active_menu_names):
            warnings.append(
                f"{name}'s auto-ordered loaf ('{last_loaf}') is not currently listed as Active on this week's Menu."
            )

        entry = {
            "name": name,
            "email": email,
            "loaf": last_loaf,
            "logistics": last_delivery or "On file",
            "logistics_details": logistics_details,
            "payment_status": payment_status,
        }
        auto_ordered.append(entry)

        if not dry_run:
            orders_ws.append_row([
                now.strftime("%m/%d/%Y %H:%M:%S"),
                name,
                email,
                sheet_summary,
                last_delivery,
                logistics_details,
                "Yes (VIP)",
                "Auto-ordered (Last Loaf)",
                "VIP Prepaid",
                payment_status,
            ], value_input_option="USER_ENTERED")

            auto_intro = (
                f"We didn't see a selection from you before this week's cutoff for our "
                f"<strong>{escape(bake_long)}</strong> bake, so we went ahead and automatically locked in "
                f"your usual loaf from last time using your last delivery preference! "
                f"Need to swap loaves or adjust pickup? Just reply to this email."
            )
            send_vip_email_fn(
                f"🍞 Your Weekly VIP Loaf is Locked In! ({bake_short})",
                email,
                name,
                order_summary=last_loaf,
                logistics=last_delivery,
                logistics_details=logistics_details,
                notes="Auto-ordered based on your last loaf selection",
                intro_html=auto_intro,
            )

    if not dry_run:
        wa.upsert_setting_value(settings_ws, "Last Auto-Order Bake Date", next_bake_raw)
        summary_html = render_auto_order_summary_html(
            next_bake_raw, auto_ordered, already_ordered, skipped_no_history, warnings
        )
        wa.send_transactional_email(
            f"Aiara Bakery VIP Auto-Order Summary ({bake_short})",
            summary_html,
            api_key=api_key,
        )

    return {
        "action": "dry_run" if dry_run else "auto_ordered",
        "next_bake_date": next_bake_raw,
        "auto_order_at": auto_order_at.isoformat(),
        "auto_ordered_count": len(auto_ordered),
        "auto_ordered": auto_ordered,
        "already_ordered_count": len(already_ordered),
        "already_ordered": already_ordered,
        "skipped_no_history": skipped_no_history,
        "warnings": warnings,
    }
