"""
Physical & digital Gift Certificate serial normalization, issuance, lookup,
and checkout redemption logic for Aiara Bakery.
"""

from datetime import datetime
import os
import re
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bakery_config as bakery_cfg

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
            initial_val = bakery_cfg.parse_price(row.get("Initial Value", 0))
            total_redeemed = bakery_cfg.parse_price(row.get("Total Redeemed", 0))
            rem_raw = row.get("Remaining Balance", "")
            remaining = (
                bakery_cfg.parse_price(rem_raw)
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
    ts = timestamp or datetime.now(bakery_cfg.NY_TZ)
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
