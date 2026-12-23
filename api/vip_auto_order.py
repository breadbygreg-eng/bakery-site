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
- Reads `Orders` by positional columns (0=Time Stamp, 1=Name, 2=Contact/Email, 3=Order Summary,
  4=Logistics, 5=Logistics Details) so header naming differences like "Time Stamp" vs "Timestamp"
  can NEVER break order detection.
- Strict fail-safes:
  * Only fires inside a tight 3-hour window on deadline night (deadline + 1h .. deadline + 4h)
    unless explicitly forced by Greg.
  * Aborts and alerts Greg if `Orders` has rows but zero timestamps can be parsed.
  * Deduplicated via `Last Auto-Order Bake Date` in `Settings` so it runs at most once per bake.
"""

from datetime import datetime, timedelta
from html import escape
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bakery_config as cfg
import weekly_automation as wa

NY_TZ = cfg.NY_TZ
LOGISTICS_SETTING_KEYS = cfg.LOGISTICS_SETTING_KEYS

COL_LAST_LOAF = "Last Loaf"
COL_LAST_DELIVERY = "Last Delivery"

# Positional column layout written by api/index.py -> sheet.worksheet("Orders").append_row([...])
ORD_COL_TIMESTAMP = 0
ORD_COL_NAME = 1
ORD_COL_EMAIL = 2
ORD_COL_SUMMARY = 3
ORD_COL_LOGISTICS = 4
ORD_COL_LOGISTICS_DETAILS = 5


def clean_loaf_summary(raw_summary):
    """Strip trailing '([SIZE UNKNOWN])' or empty parenthetical size artifacts from stored order summaries."""
    text = str(raw_summary or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s*\(\[SIZE UNKNOWN\]\)\s*$", "", text, flags=re.IGNORECASE).strip()
    return text


def parse_order_timestamp(ts_str):
    """Parse timestamps written to the Orders sheet (24h, 12h AM/PM, or ISO) into America/New_York datetimes."""
    raw = str(ts_str or "").strip()
    if not raw:
        return None
    # Collapse repeated spaces (e.g. "12/8/2026  9:38:19 PM")
    raw = re.sub(r"\s+", " ", raw)
    formats = (
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%y %H:%M:%S",
        "%m/%d/%y %H:%M",
        "%m/%d/%y %I:%M:%S %p",
        "%m/%d/%y %I:%M %p",
        "%m/%d/%Y",
        "%m/%d/%y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    )
    for fmt in formats:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=NY_TZ)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(NY_TZ) if dt.tzinfo else dt.replace(tzinfo=NY_TZ)
    except ValueError:
        return None


def _norm_key(k):
    """Normalize a column header name for resilient matching (e.g. 'Time Stamp' -> 'timestamp')."""
    return re.sub(r"[^a-z0-9]", "", str(k or "").strip().lower())


def _first_by_norm_keys(row, normalized_candidates):
    for k, v in row.items():
        if _norm_key(k) in normalized_candidates:
            val = str(v or "").strip()
            if val:
                return val
    return ""


def _get_row_email(row):
    val = _first_by_norm_keys(row, {"email", "contact", "emailaddress", "customeremail"}).lower()
    return val if "@" in val else ""


def _get_row_summary(row):
    val = _first_by_norm_keys(row, {"ordersummary", "order", "items", "loaf", "summary"})
    return clean_loaf_summary(val) if val else ""


def _get_row_logistics(row):
    return _first_by_norm_keys(
        row,
        {"logistics", "pickuplocation", "pickupoption", "delivery", "deliveryoption", "destination", "location", "pickupdelivery"},
    )


def _get_row_logistics_details(row):
    val = _first_by_norm_keys(row, {"logisticsdetails", "window", "pickupwindow", "deliverywindow", "details", "timewindow"})
    return "" if val.upper() == "N/A" or val.lower() == wa.PREORDER_DETAILS_MARKER.lower() else val


def _get_row_timestamp(row):
    val = _first_by_norm_keys(row, {"timestamp", "date", "datetime", "orderdate", "ordertime", "submitted", "created"})
    return parse_order_timestamp(val) if val else None


def load_normalized_orders(orders_ws):
    """
    Load Orders rows into normalized dicts:
      {"timestamp": datetime|None, "email": str, "loaf": str, "logistics": str, "logistics_details": str}

    Prefers positional `get_all_values()` matching api/index.py's exact 10-column append_row layout
    (0=Time Stamp, 1=Name, 2=Contact, 3=Order Summary, 4=Logistics, 5=Logistics Details),
    with a graceful fallback to `get_all_records()` if the worksheet mock/object doesn't implement get_all_values().
    """
    normalized = []
    if hasattr(orders_ws, "get_all_values"):
        values = orders_ws.get_all_values()
        if values and len(values) > 1:
            for row in values[1:]:
                def cell(i):
                    return str(row[i]).strip() if i < len(row) else ""

                email = cell(ORD_COL_EMAIL).lower()
                loaf = clean_loaf_summary(cell(ORD_COL_SUMMARY))
                if not email and not loaf:
                    continue
                details = cell(ORD_COL_LOGISTICS_DETAILS)
                is_placeholder = details.upper() == "N/A" or details.lower() == wa.PREORDER_DETAILS_MARKER.lower()
                normalized.append({
                    "timestamp": parse_order_timestamp(cell(ORD_COL_TIMESTAMP)),
                    "email": email if "@" in email else "",
                    "loaf": loaf,
                    "logistics": cell(ORD_COL_LOGISTICS),
                    "logistics_details": "" if is_placeholder else details,
                })
            return normalized

    # Fallback to header-normalized dict records
    for row in orders_ws.get_all_records():
        email = _get_row_email(row)
        loaf = _get_row_summary(row)
        if not email and not loaf:
            continue
        normalized.append({
            "timestamp": _get_row_timestamp(row),
            "email": email,
            "loaf": loaf,
            "logistics": _get_row_logistics(row),
            "logistics_details": _get_row_logistics_details(row),
        })
    return normalized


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


def normalize_single_vip_loaf(summary, addon_names=None):
    """
    Normalize a VIP order summary down to a single subscription loaf (`1x <Loaf Name>`):
    - Strips trailing '([SIZE UNKNOWN])' artifacts.
    - Excludes non-subscription add-ons (driven by Menu VIP='Add-on' names when supplied,
      with a safe 'cookie' fallback when called without Menu context).
    - Keeps only the first bread loaf and caps quantity at 1x (so ordering 2x one week
      never causes 2x to be auto-ordered in future weeks).
    """
    cleaned = clean_loaf_summary(summary)
    if not cleaned:
        return ""
    if re.search(r"(?:^|,\s*)\d+\s*x\s+", cleaned, re.IGNORECASE):
        parts = [p.strip() for p in re.split(r",\s*(?=\d+\s*x\s+)", cleaned, flags=re.IGNORECASE) if p.strip()]
    else:
        parts = [p.strip() for p in cleaned.split(",") if p.strip()]

    addon_lookup = {str(n).strip().lower() for n in (addon_names or []) if str(n).strip()}

    def _is_addon_part(part):
        item_name = cfg.clean_item_name(part).lower()
        if item_name in addon_lookup:
            return True
        if any(addon in item_name for addon in addon_lookup):
            return True
        return "cookie" in item_name

    loaf_parts = [p for p in parts if not _is_addon_part(p)]
    if not loaf_parts:
        return ""

    loaf_name = cfg.clean_item_name(loaf_parts[0])
    return f"1x {loaf_name}" if loaf_name else ""


def record_vip_last_order(sheet, email, loaf_summary, logistics_choice, addon_names=None):
    """
    Update `Last Loaf` and `Last Delivery` on `Bread Subscriptions` for `email`.
    Called immediately when a VIP submits an order via /vip-submit.
    """
    target_email = (email or "").strip().lower()
    clean_loaf = normalize_single_vip_loaf(loaf_summary, addon_names=addon_names)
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


def find_latest_order_for_email(normalized_orders, email):
    """
    Scan normalized `Orders` rows newest-to-oldest for `email` and return
    {"loaf": ..., "logistics": ..., "logistics_details": ..., "timestamp": ...} or None.
    """
    target = (email or "").strip().lower()
    if not target:
        return None

    matches = []
    for idx, row in enumerate(normalized_orders):
        if row.get("email") != target:
            continue
        loaf = row.get("loaf") or ""
        if not loaf:
            continue
        ts = row.get("timestamp")
        matches.append((ts or datetime.min.replace(tzinfo=NY_TZ), idx, {
            "loaf": loaf,
            "logistics": row.get("logistics") or "",
            "logistics_details": row.get("logistics_details") or "",
            "timestamp": ts,
        }))

    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]))
    return matches[-1][2]


def find_order_since(normalized_orders, email, cycle_start_dt):
    """Return the most recent order row for `email` at or after `cycle_start_dt`, or None."""
    target = (email or "").strip().lower()
    if not target:
        return None
    matches = []
    for idx, row in enumerate(normalized_orders):
        if row.get("email") != target:
            continue
        ts = row.get("timestamp")
        if ts and ts >= cycle_start_dt:
            matches.append((ts, idx, row))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]))
    return matches[-1][2]


def has_ordered_since(normalized_orders, email, cycle_start_dt):
    """Return True if `email` has an order row in `Orders` at or after `cycle_start_dt`."""
    return find_order_since(normalized_orders, email, cycle_start_dt) is not None


def resolve_current_delivery_window(logistics_choice, settings, fallback_window=""):
    """Look up THIS week's live pickup/delivery window in Settings for the VIP's last destination."""
    choice = (logistics_choice or "").strip()
    setting_key = LOGISTICS_SETTING_KEYS.get(choice)
    if setting_key:
        raw = str(settings.get(setting_key) or "").strip()
        if raw:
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


def render_auto_order_summary_html(
    bake_date_str,
    auto_ordered,
    already_ordered,
    skipped_no_history,
    warnings,
    review_only=False,
):
    """Render concise HTML summary (or Review-Only Preview) sent to Greg."""
    if review_only:
        header_title = "VIP Auto-Order Preview (Review Only)"
        header_sub = f"Bake Date: {escape(bake_date_str)} &bull; NO orders placed &bull; NO VIP emails sent"
        section_heading = f"VIPs Who WOULD Be Auto-Ordered &amp; Emailed ({len(auto_ordered)})"
        empty_msg = "No VIPs would be auto-ordered &mdash; every active VIP with a loaf on file already ordered before the cutoff!"
        review_banner = """
            <div style="background:#fffbeb;border:1px solid #f6e05e;border-left:5px solid #d69e2e;padding:14px 18px;margin-bottom:20px;border-radius:4px;">
                <p style="margin:0 0 8px 0;"><strong>Review-Only Safety Mode Active:</strong> Nothing was written to <code>Orders</code> and <strong>zero emails were sent to VIPs</strong>.</p>
                <p style="margin:0;font-size:0.9rem;color:#555;">
                    &bull; To place the orders above right now, click <strong>&#x1F35E; Bakery Tools &rarr; Run VIP Auto-Orders Now</strong> (or reply in chat).<br>
                    &bull; Once you're confident the check is accurate, change <code>VIP Auto-Order Mode</code> in your <code>Settings</code> tab from <strong>Review Only</strong> to <strong>Auto</strong> to enable automatic ordering &amp; emails.
                </p>
            </div>
        """
    else:
        header_title = "VIP Auto-Order Summary"
        header_sub = f"Bake Date: {escape(bake_date_str)} &bull; 1 Hour Post-Deadline Run"
        section_heading = f"Auto-Ordered ({len(auto_ordered)})"
        empty_msg = "All active VIPs with a loaf on file had already ordered before the cutoff!"
        review_banner = ""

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
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Loaf</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Delivery / Pickup</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Status</th>
                    </tr>
                </thead>
                <tbody>{auto_rows}</tbody>
            </table>
        """
    else:
        auto_section = f"<p style='color:#27ae60;font-weight:bold;'>{empty_msg}</p>"

    if already_ordered:
        already_rows = "".join(
            f"<tr>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'><strong>{escape(x['name'])}</strong><br><small style='color:#666;'>{escape(x['email'])}</small></td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(x.get('loaf') or 'On file')}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(x.get('ordered_at') or '')}</td>"
            f"</tr>"
            for x in already_ordered
        )
        already_html = f"""
            <table style="width:100%;border-collapse:collapse;font-size:0.9rem;margin-top:8px;">
                <thead>
                    <tr style="background:#f9fafb;text-align:left;">
                        <th style="padding:8px;border-bottom:2px solid #ddd;">Subscriber</th>
                        <th style="padding:8px;border-bottom:2px solid #ddd;">Order Found</th>
                        <th style="padding:8px;border-bottom:2px solid #ddd;">Ordered At</th>
                    </tr>
                </thead>
                <tbody>{already_rows}</tbody>
            </table>
        """
    else:
        already_html = "<p style='color:#666;'>None</p>"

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
            <h2 style="margin:0;">{header_title}</h2>
            <p style="margin:6px 0 0;color:#d4a373;font-size:0.9rem;">{header_sub}</p>
        </div>
        <div style="padding:24px;">
            {review_banner}
            <h3 style="color:#5d4037;margin-top:0;">{section_heading}</h3>
            {auto_section}
            {warning_html}
            {skipped_html}
            <h3 style="color:#5d4037;">Already Ordered Before Cutoff ({len(already_ordered)})</h3>
            {already_html}
        </div>
    </div>
</body>
</html>"""


def run_vip_auto_order(sheet, send_vip_email_fn, now_ny=None, force=False, dry_run=False, live=False, api_key=None):
    """
    Check Active VIPs at 1 hour past the ordering deadline.

    Safety Mode (`Settings["VIP Auto-Order Mode"]`, defaults to `"Review Only"`):
    - In `"Review Only"` mode (default unless `live=True` or Settings is set to `"Auto"`):
      Emails ONLY Greg a preview table showing who WOULD be auto-ordered and who ALREADY ordered
      (with exact parsed timestamps). Writes ZERO rows to `Orders` and sends ZERO emails to VIPs!
    - In `"Auto"` mode (or when Greg explicitly triggers with `live=True`):
      Appends the missing Active VIP orders to `Orders`, sends confirmation emails to those VIPs,
      and emails Greg the summary.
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
    last_preview_raw = str(settings.get("Last Auto-Order Preview Bake Date", "")).strip()
    store_status = str(settings.get("Store Status", "")).strip()
    mode_raw = str(settings.get("VIP Auto-Order Mode", "")).strip()
    is_auto_mode = live or (mode_raw.lower() == "auto")
    review_only = (not dry_run) and (not is_auto_mode)

    if not next_bake_raw:
        return {"action": "skipped", "reason": "Next Bake Date is empty"}

    bake_dt = wa.parse_bake_date(next_bake_raw)
    if not bake_dt:
        return {"action": "error", "reason": f"Could not parse Next Bake Date '{next_bake_raw}'"}

    deadline_dt, _ = cfg.compute_bake_deadline(bake_dt)
    auto_order_at = deadline_dt + timedelta(hours=1)
    # Tight 3-hour window on deadline night ONLY (e.g. 9:00 PM - 12:00 AM ET) so it can never fire a day late
    auto_order_window_end = auto_order_at + timedelta(hours=3)

    if not force:
        if store_status.lower() == "closed":
            return {"action": "skipped", "reason": "Store Status is Closed"}
        if last_auto_raw == next_bake_raw:
            return {"action": "skipped", "reason": f"Auto-orders already processed for {next_bake_raw}"}
        if review_only and last_preview_raw == next_bake_raw:
            return {"action": "skipped", "reason": f"Review-only preview already sent for {next_bake_raw}"}
        if now < auto_order_at:
            return {
                "action": "skipped",
                "reason": f"Waiting until 1 hour past deadline ({auto_order_at.strftime('%m/%d/%Y %I:%M %p %Z')})",
                "auto_order_at": auto_order_at.isoformat(),
            }
        if now > auto_order_window_end:
            return {
                "action": "skipped",
                "reason": f"Auto-order window for {next_bake_raw} already closed at {auto_order_window_end.strftime('%m/%d/%Y %I:%M %p %Z')}",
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
    normalized_orders = load_normalized_orders(orders_ws)

    # FAIL-SAFE: If Orders has rows but ZERO timestamps parsed, abort rather than risking duplicate auto-orders!
    if normalized_orders and not any(o["timestamp"] is not None for o in normalized_orders):
        reason = "Safety abort: Orders sheet has rows but no timestamps could be parsed; skipped auto-ordering to prevent duplicates."
        if not dry_run:
            wa.send_transactional_email(
                f"Aiara Bakery VIP Auto-Order Safety Alert ({next_bake_raw})",
                f"<p>{escape(reason)}</p>",
                api_key=api_key,
            )
        return {"action": "aborted", "reason": reason}

    active_menu_names = []
    addon_menu_names = []
    try:
        menu_records = sheet.worksheet("Menu").get_all_records()
        active_menu_names = [
            str(m.get("Item Name", "")).strip()
            for m in menu_records
            if str(m.get("Status", "")).strip() == "Active"
        ]
        addon_menu_names = [
            str(m.get("Item Name", "")).strip()
            for m in menu_records
            if cfg.is_vip_addon_item(m) and str(m.get("Item Name", "")).strip()
        ]
    except Exception:
        pass

    should_execute_live = (not dry_run) and (not review_only)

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

        # Backfill/refresh Last Loaf & Last Delivery from Orders if missing (always capped to 1x single loaf!)
        raw_last_loaf = str(sub.get(COL_LAST_LOAF, "")).strip()
        last_loaf = normalize_single_vip_loaf(raw_last_loaf, addon_names=addon_menu_names)
        if last_loaf and raw_last_loaf and last_loaf != raw_last_loaf:
            if not dry_run and COL_LAST_LOAF in header_map:
                subs_ws.update_cell(row_idx, header_map[COL_LAST_LOAF], last_loaf)
        last_delivery = str(sub.get(COL_LAST_DELIVERY, "")).strip()
        latest_order = None

        if not last_loaf or not last_delivery:
            latest_order = find_latest_order_for_email(normalized_orders, email)
            if latest_order:
                if not last_loaf and latest_order["loaf"]:
                    last_loaf = normalize_single_vip_loaf(latest_order["loaf"], addon_names=addon_menu_names)
                    if last_loaf and not dry_run and COL_LAST_LOAF in header_map:
                        subs_ws.update_cell(row_idx, header_map[COL_LAST_LOAF], last_loaf)
                if not last_delivery and latest_order["logistics"] in LOGISTICS_SETTING_KEYS:
                    last_delivery = latest_order["logistics"]
                    if not dry_run and COL_LAST_DELIVERY in header_map:
                        subs_ws.update_cell(row_idx, header_map[COL_LAST_DELIVERY], last_delivery)

        existing_order = find_order_since(normalized_orders, email, cycle_start_dt)
        if existing_order:
            ordered_ts = existing_order.get("timestamp")
            already_ordered.append({
                "name": name,
                "email": email,
                "loaf": existing_order.get("loaf") or "",
                "ordered_at": ordered_ts.strftime("%m/%d/%Y %I:%M %p") if ordered_ts else "",
            })
            continue

        if not last_loaf:
            skipped_no_history.append({"name": name, "email": email})
            continue

        fallback_window = latest_order["logistics_details"] if latest_order else ""
        logistics_details = resolve_current_delivery_window(last_delivery, settings, fallback_window=fallback_window)

        loaf_size = str(sub.get("Size", "")).strip()
        sheet_summary = f"{last_loaf} ({loaf_size})" if loaf_size and f"({loaf_size})" not in last_loaf else last_loaf
        has_mg = cfg.has_multigrain_upgrade(last_loaf)
        payment_status = f"Paid (Pending ${int(cfg.MULTIGRAIN_UPGRADE_FEE)})" if has_mg else "Paid"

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

        if should_execute_live:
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

    if review_only:
        # Ensure VIP Auto-Order Mode is visible in Settings so Greg can flip it to "Auto" whenever ready
        if not mode_raw:
            wa.upsert_setting_value(settings_ws, "VIP Auto-Order Mode", "Review Only")
        wa.upsert_setting_value(settings_ws, "Last Auto-Order Preview Bake Date", next_bake_raw)
        preview_html = render_auto_order_summary_html(
            next_bake_raw, auto_ordered, already_ordered, skipped_no_history, warnings, review_only=True
        )
        wa.send_transactional_email(
            f"[REVIEW ONLY] VIP Auto-Order Check ({bake_short}) — {len(auto_ordered)} to email",
            preview_html,
            api_key=api_key,
        )
    elif should_execute_live:
        wa.upsert_setting_value(settings_ws, "Last Auto-Order Bake Date", next_bake_raw)
        summary_html = render_auto_order_summary_html(
            next_bake_raw, auto_ordered, already_ordered, skipped_no_history, warnings, review_only=False
        )
        wa.send_transactional_email(
            f"Aiara Bakery VIP Auto-Order Summary ({bake_short})",
            summary_html,
            api_key=api_key,
        )

    action_label = "dry_run" if dry_run else ("review_only" if review_only else "auto_ordered")
    return {
        "action": action_label,
        "mode": "Auto" if is_auto_mode else "Review Only",
        "next_bake_date": next_bake_raw,
        "auto_order_at": auto_order_at.isoformat(),
        "auto_ordered_count": len(auto_ordered),
        "auto_ordered": auto_ordered,
        "already_ordered_count": len(already_ordered),
        "already_ordered": already_ordered,
        "skipped_no_history": skipped_no_history,
        "warnings": warnings,
    }
