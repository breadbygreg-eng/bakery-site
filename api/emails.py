"""
Transactional HTML email builders for Aiara Bakery (order receipts, VIP confirmations,
subscription welcome, monthly billing reminder, and gift certificate reservations).
"""

import html
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bakery_config as bakery_cfg
import pricing as pricing_mod


def wrap_email_html(inner_html, font_family="sans-serif"):
    """Wrap transactional email inner content in Aiara Bakery's standard outer email card."""
    return (
        f'<html><body style="font-family:{font_family};line-height:1.6;color:#333;">'
        '<div style="max-width:600px;margin:0 auto;padding:20px;border:1px solid #eee;border-radius:8px;">'
        f"{inner_html}"
        "</div></body></html>"
    )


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
    if bakery_cfg.is_placeholder_window(clean_window):
        clean_window = ""
    clean_notes = (notes or "").strip()

    if not any([clean_logistics, clean_window, clean_notes]):
        return ""

    delivery_selected = pricing_mod.is_special_delivery(clean_logistics)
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


def build_bakery_email(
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
    """Build (subject, html_content) for a regular or Pre-Order customer order confirmation."""
    formatted_total = bakery_cfg.format_currency(total)
    delivery_amt = round(max(0.0, float(delivery_fee or 0.0)), 2)
    gc_applied_amt = round(float(gc_applied or 0.0), 2)
    due_amt = (
        round(float(amount_due), 2)
        if amount_due is not None
        else round(bakery_cfg.parse_price(formatted_total), 2)
    )
    formatted_due = f"{due_amt:.2f}"
    order_items = pricing_mod.parse_order_items(order_summary)
    receipt_rows = build_receipt_rows_html(order_items)
    if delivery_amt > 0:
        receipt_rows += (
            '<tr>'
            '<td style="padding:8px 0;border-bottom:1px solid #ece4d8;color:#5d4037;">Delivery Fee</td>'
            f'<td style="padding:8px 0;border-bottom:1px solid #ece4d8;text-align:right;color:#5d4037;font-weight:bold;white-space:nowrap;">+${delivery_amt:.2f}</td>'
            '</tr>'
        )
    email_logistics_details = (
        "" if (is_late and not pricing_mod.is_special_delivery(logistics)) else logistics_details
    )
    pickup_details_html = build_pickup_details_html(logistics, email_logistics_details, notes)
    safe_name = html.escape(name.strip()) if name else ""
    encoded_recipient = urllib.parse.quote((recipient or "").strip(), safe="")
    safe_serial = html.escape((gc_serial or "").strip())
    unsubscribe_url = f"{bakery_cfg.SITE_URL}/unsubscribe?email={encoded_recipient}"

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
                <p>{"Remaining Balance Due" if gc_applied_amt > 0 else "Total Due"}: <strong>${formatted_due}</strong>. Venmo to <strong>{bakery_cfg.VENMO_HANDLE}</strong>.</p>
                <a href="{bakery_cfg.VENMO_URL}" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay ${formatted_due} with Venmo</a>
                <p style="margin-top:15px;font-size:0.85em;">No Venmo? Zelle: <strong>{bakery_cfg.ZELLE_EMAIL}</strong></p>
            </div>
        """

    inner_html = f"""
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
    """
    return subject, wrap_email_html(inner_html)


def build_subscription_email_html(name=None):
    """Build HTML content for new VIP Bread Club subscription welcome email."""
    safe_name = html.escape(name.strip()) if name else ""
    inner_html = f"""
            <h2 style="color:#d4a373;">Welcome to the {bakery_cfg.CLUB_NAME}{"" if not safe_name else ", " + safe_name}! 🍞</h2>
            <div style="background:#fdfaf5;padding:20px;border-left:4px solid #d4a373;margin:25px 0;">
                <h3 style="margin-top:0;color:#5d4037;">How the Billing Works</h3>
                <p>Subscriptions are ${int(bakery_cfg.VIP_MONTHLY_PRICE)}/month. <strong>I'll send your first payment request email on the first of the month.</strong></p>
            </div>
            <p>Welcome to the club!</p>
    """
    return wrap_email_html(inner_html, font_family="'Lato',sans-serif")


def build_vip_email_html(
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
    """Build HTML content for VIP Bread Club order confirmation email."""
    safe_name = html.escape(name.strip()) if name else ""
    order_items = pricing_mod.parse_order_items(order_summary)
    receipt_rows = build_receipt_rows_html(order_items)
    pickup_details_html = build_pickup_details_html(logistics, logistics_details, notes)
    has_premium = bakery_cfg.has_multigrain_upgrade(order_summary)
    addon_amt = float(addon_total or 0.0)
    extra_loaf_amt = float(extra_loaf_total or 0.0)
    upgrade_amt = (
        float(upgrade_fee)
        if upgrade_fee is not None
        else (bakery_cfg.MULTIGRAIN_UPGRADE_FEE if has_premium else 0.0)
    )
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
            if pricing_mod.is_special_delivery(logistics)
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
                <p style="margin:0 0 12px 0;font-size:0.92em;">Please send <strong>${formatted_due}</strong> via Venmo to <strong>{bakery_cfg.VENMO_HANDLE}</strong> (or Zelle to <strong>{bakery_cfg.ZELLE_EMAIL}</strong>).</p>
                <a href="{bakery_cfg.VENMO_URL}" style="display:inline-block;background:#008CFF;color:#ffffff;padding:10px 20px;text-decoration:none;border-radius:4px;font-weight:bold;font-size:0.92em;">Pay ${formatted_due} with Venmo</a>
            </div>
        """
    else:
        formatted_due = f"{due_amt:.2f}"
        status_cell_html = f'<td style="padding:12px 0 0 0;text-align:right;font-weight:bold;color:#9b2c2c;">VIP + ${formatted_due} Upgrade</td>'
        upgrade_notice = f"""
            <div style="background:#fff5f5;padding:15px;border:1px solid #feb2b2;border-left:4px solid #c53030;border-radius:4px;margin:20px 0;color:#9b2c2c;">
                <p style="margin:0 0 8px 0;"><strong>Multi-grain Upgrade Fee (${formatted_due}):</strong> Your VIP subscription covers your weekly loaf, with a <strong>${formatted_due} upgrade fee</strong> for the Multi-grain selection.</p>
                <p style="margin:0;font-size:0.9em;">Please send ${formatted_due} via Venmo to <strong>{bakery_cfg.VENMO_HANDLE}</strong> (or Zelle to <strong>{bakery_cfg.ZELLE_EMAIL}</strong>).</p>
            </div>
        """

    inner_html = f"""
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
    """
    return wrap_email_html(inner_html)


def build_monthly_billing_email_html(name=None):
    """Build HTML content for monthly VIP dues follow-up reminder email."""
    safe_name = html.escape((name or "VIP").strip())
    inner_html = f"""
            <h2 style="color:#5d4037;">It's Bread Month, {safe_name}! 🍞</h2>
            <p>It is the 1st of the month. Time to secure your spot for upcoming bakes.</p>
            <div style="background:#fdfaf5;padding:25px;border:1px solid #d4a373;text-align:center;margin:25px 0;">
                <h3 style="margin-top:0;">Monthly Dues: ${bakery_cfg.VIP_MONTHLY_PRICE:.2f}</h3>
                <a href="{bakery_cfg.VENMO_URL}" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay with Venmo</a>
            </div>
            <p style="font-size:0.9em;color:#666;">Reply to pause or pay via Zelle (<strong>{bakery_cfg.ZELLE_EMAIL}</strong>).</p>
    """
    return wrap_email_html(inner_html, font_family="'Lato',sans-serif")


def build_gift_card_purchase_email_html(
    purchaser_name,
    serials,
    amount_each,
    quantity,
    total_due,
    recipient_name="",
    delivery_method="",
    notes="",
):
    """Build HTML content for an online gift certificate purchase confirmation."""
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

    inner_html = f"""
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
                <p style="margin:0 0 10px 0;">Please send <strong>${total_due:.2f}</strong> via Venmo (<strong>{bakery_cfg.VENMO_HANDLE}</strong>) or Zelle (<strong>{bakery_cfg.ZELLE_EMAIL}</strong>), and include <strong>{html.escape(memo_hint)}</strong> in the payment note so your certificate activates automatically.</p>
                <a href="{bakery_cfg.VENMO_URL}" style="display:inline-block;background:#008CFF;color:white;padding:12px 25px;text-decoration:none;border-radius:4px;font-weight:bold;">Pay ${total_due:.2f} with Venmo</a>
            </div>
            <p style="font-size:0.9em;color:#666;">Recipients don&rsquo;t need to be registered ahead of time&mdash;when they enter the code on their first bread order, the card automatically registers to them and tracks any remaining balance.</p>
            <p>Warmly,<br><strong>Greg</strong><br>Aiara Bakery</p>
    """
    return wrap_email_html(inner_html)
