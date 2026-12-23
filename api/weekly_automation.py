"""
Aiara Bakery Weekly Email & Brevo List Curation Automation.

Features:
- Syncs Google Sheets (`Subscribers` and `Bread Subscriptions`) into Brevo lists:
  * List 2 (Weekly Menu Subscribers): Active rows from `Subscribers` (respecting Brevo unsubscribes/blacklists)
  * List 3 (VIP): `Active` rows from `Bread Subscriptions` (removes `Paused` members from List 3)
  * List 4 (VIP ALL): Both `Active` and `Paused` rows from `Bread Subscriptions`
- Runs a Flag-First spam-bot & deliverability audit (NEVER deletes contacts automatically).
- Creates Brevo DRAFT campaigns for VIP and Regular subscribers matching Aiara Bakery's branding
  (automatically using the Monthly VIP Dues version to List 4 on the first bake of each month).
- Sends test previews + the Flag-First audit report ONLY to greg@aiarabakery.com.
"""

from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

# --- CONSTANTS ---
BREVO_API_BASE = "https://api.brevo.com/v3"
SENDER_NAME = "Aiara Bakery"
SENDER_EMAIL = "greg@aiarabakery.com"
OWNER_EMAIL = "greg@aiarabakery.com"
ZELLE_EMAIL = "breadbygreg@gmail.com"
CLUB_NAME = "VIP Bread Club"
SITE_URL = "https://aiarabakery.com"
VIP_URL = "https://aiarabakery.com/vip"
VENMO_URL = "https://venmo.com/aiarabakery"

LIST_REGULAR = int(os.environ.get("BREVO_LIST_REGULAR", "2"))
LIST_VIP_ACTIVE = int(os.environ.get("BREVO_LIST_VIP", "3"))
LIST_VIP_ALL = int(os.environ.get("BREVO_LIST_VIP_ALL", "4"))

PREORDER_DETAILS_MARKER = "TBD (Pre-Order)"

LOGISTICS_SETTING_KEYS = {
    "Clarksburg Resident (Pickup)": "Pickup Windows",
    "Washington, DC 29th St NW": "DC Pickup Windows",
    "WWS (Pickup)": "WWS (Pickup) Info",
    "8001 Woodmont (Front desk delivery)": "8001 Woodmont (Front desk delivery)",
}

KNOWN_GOOD_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "hotmail.com", "outlook.com",
    "live.com", "icloud.com", "me.com", "mac.com", "aol.com", "comcast.net",
    "verizon.net", "proton.me", "protonmail.com", "washingtonwaldorf.org",
    "aiarabakery.com",
}

DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com",
    "throwaway.email", "yopmail.com", "sharklasers.com", "trashmail.com",
    "fakeinbox.com", "getnada.com", "dispostable.com", "maildrop.cc",
}

COMMON_DOMAIN_TYPOS = {
    "gmail.con": "gmail.com",
    "gmail.co": "gmail.com",
    "gmail.cm": "gmail.com",
    "gmial.com": "gmail.com",
    "gmal.com": "gmail.com",
    "gamil.com": "gmail.com",
    "gnail.com": "gmail.com",
    "yahoo.con": "yahoo.com",
    "yaho.com": "yahoo.com",
    "hotmail.con": "hotmail.com",
    "hotmial.com": "hotmail.com",
    "icloud.con": "icloud.com",
    "outlook.con": "outlook.com",
    "washingtonwaldorf.com": "washingtonwaldorf.org",
}

EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")


# --- BREVO API CLIENT ---

def brevo_request(method, path, payload=None, api_key=None, timeout=15):
    """Execute a Brevo v3 REST API call and return (status_code, parsed_body)."""
    key = api_key or os.environ.get("BREVO_API_KEY")
    if not key:
        raise RuntimeError("BREVO_API_KEY is not configured")

    url = f"{BREVO_API_BASE}/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("api-key", key)
    req.add_header("accept", "application/json")
    if data is not None:
        req.add_header("content-type", "application/json")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"error": raw}


def fetch_all_brevo_contacts(api_key=None):
    """Fetch all Brevo contacts with pagination."""
    contacts = []
    offset = 0
    limit = 500
    while True:
        status, body = brevo_request("GET", f"contacts?limit={limit}&offset={offset}", api_key=api_key)
        if status != 200:
            raise RuntimeError(f"Failed to fetch Brevo contacts ({status}): {body}")
        batch = body.get("contacts", [])
        contacts.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return contacts


def upsert_brevo_subscriber(email, list_ids=None, name=None, api_key=None):
    """Safely upsert a single contact into Brevo without un-blacklisting unsubscribes."""
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        return None
    target_lists = list_ids or [LIST_REGULAR]

    # Check if contact exists and is blacklisted so we never override an unsubscribe
    status, existing = brevo_request("GET", f"contacts/{urllib.parse.quote(email)}", api_key=api_key)
    if status == 200 and existing.get("emailBlacklisted"):
        return {"skipped": True, "reason": "blacklisted"}

    payload = {
        "email": email,
        "listIds": target_lists,
        "updateEnabled": True,
    }
    if name:
        parts = name.strip().split(None, 1)
        attrs = {"FIRSTNAME": parts[0]}
        if len(parts) > 1:
            attrs["LASTNAME"] = parts[1]
        payload["attributes"] = attrs

    st, res = brevo_request("POST", "contacts", payload, api_key=api_key)
    return {"status": st, "response": res}


def unsubscribe_brevo_contact(email, api_key=None):
    """Blacklist an email address in Brevo so it never receives future campaign emails."""
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        return None
    st, res = brevo_request(
        "PUT",
        f"contacts/{urllib.parse.quote(email)}",
        {"emailBlacklisted": True},
        api_key=api_key,
    )
    if st == 404:
        st, res = brevo_request(
            "POST",
            "contacts",
            {"email": email, "emailBlacklisted": True, "updateEnabled": True},
            api_key=api_key,
        )
    return {"status": st, "response": res}


def has_paid_for_month(last_date_paid_str, ref_dt=None):
    """Return True if Last Date Paid is within the reference month or the last 10 days of the prior month."""
    if not last_date_paid_str:
        return False
    paid_dt = parse_bake_date(last_date_paid_str)
    if not paid_dt:
        return False
    now = ref_dt or datetime.now(ZoneInfo("America/New_York"))
    if paid_dt.year == now.year and paid_dt.month == now.month:
        return True
    # Also treat early payments made in the last 10 days of the previous month (e.g., Nov 30 for Dec) as paid!
    return timedelta(days=0) <= (now - paid_dt) <= timedelta(days=10)


def send_transactional_email(subject, html_content, recipient=OWNER_EMAIL, api_key=None, bcc=None, timeout=15):
    """Send an instant transactional email via Brevo SMTP API."""
    payload = {
        "sender": {"name": SENDER_NAME, "email": SENDER_EMAIL},
        "to": [{"email": recipient}],
        "subject": subject,
        "htmlContent": html_content,
    }
    if bcc:
        bcc_clean = str(bcc).strip()
        if bcc_clean and bcc_clean.lower() != str(recipient or "").strip().lower():
            payload["bcc"] = [{"email": bcc_clean}]
    return brevo_request("POST", "smtp/email", payload, api_key=api_key, timeout=timeout)


# --- GOOGLE SHEETS -> BREVO SYNC ---

def compute_sync_plan(sheet_subscribers, sheet_vips, brevo_contacts):
    """
    Compute exact additions/removals to keep Brevo lists synced with Google Sheets:
    - List 2 (Regular): All Active rows from `Subscribers` not blacklisted in Brevo.
    - List 3 (VIP): `Active` rows from `Bread Subscriptions` (removes `Paused`/other from List 3).
    - List 4 (VIP ALL): `Active` and `Paused` rows from `Bread Subscriptions`.

    Never deletes contacts from Brevo and never re-adds blacklisted/unsubscribed contacts.
    """
    by_email = {
        (c.get("email") or "").strip().lower(): c
        for c in brevo_contacts
        if c.get("email")
    }

    new_contacts = []  # list of {"email": ..., "name": ..., "listIds": [...]}
    add_to_list = {LIST_REGULAR: set(), LIST_VIP_ACTIVE: set(), LIST_VIP_ALL: set()}
    remove_from_list = {LIST_VIP_ACTIVE: set()}
    skipped_blacklisted = []

    def ensure_membership(email, list_ids, name=""):
        email = (email or "").strip().lower()
        if not EMAIL_RE.match(email):
            return
        existing = by_email.get(email)
        if existing:
            if existing.get("emailBlacklisted"):
                skipped_blacklisted.append(email)
                return
            current_lists = set(existing.get("listIds") or [])
            for lid in list_ids:
                if lid not in current_lists:
                    add_to_list[lid].add(email)
        else:
            # Merge if already queued in new_contacts
            for nc in new_contacts:
                if nc["email"] == email:
                    nc["listIds"] = sorted(set(nc["listIds"]) | set(list_ids))
                    if name and not nc.get("name"):
                        nc["name"] = name
                    return
            new_contacts.append({"email": email, "name": name, "listIds": sorted(set(list_ids))})

    # 1. Regular subscribers (`Subscribers` sheet: columns Timestamp, Email, Status)
    for row in sheet_subscribers:
        email = (
            row.get("Email")
            or row.get("Email Address")
            or row.get("email")
            or row.get("Contact")
            or ""
        ).strip().lower()
        if not email:
            for val in row.values():
                candidate = str(val or "").strip().lower()
                if EMAIL_RE.match(candidate):
                    email = candidate
                    break
        status = str(row.get("Status") or "Active").strip().lower()
        if email and status in ("", "active"):
            ensure_membership(email, [LIST_REGULAR])

    # 2. VIP subscribers (`Bread Subscriptions`: Name, Email, Status, Last Date Paid)
    #    - Active  -> List 2 (Regular), List 3 (Active VIP), List 4 (VIP ALL / monthly dues)
    #    - Paused  -> List 2 (Regular), List 4 (VIP ALL / monthly dues); removed from List 3
    #    - Pending -> List 2 (Regular) ONLY (excluded from VIP lists & monthly dues until Active on the 1st)
    active_vip_emails = set()
    all_vip_emails = set()
    for row in sheet_vips:
        email = (row.get("Email") or row.get("email") or "").strip().lower()
        name = str(row.get("Name") or "").strip()
        status = str(row.get("Status") or "").strip().lower()
        if not EMAIL_RE.match(email):
            continue
        if status == "active":
            active_vip_emails.add(email)
            all_vip_emails.add(email)
            ensure_membership(email, [LIST_REGULAR, LIST_VIP_ACTIVE, LIST_VIP_ALL], name=name)
        elif status == "paused":
            all_vip_emails.add(email)
            ensure_membership(email, [LIST_REGULAR, LIST_VIP_ALL], name=name)
        elif status == "pending":
            ensure_membership(email, [LIST_REGULAR], name=name)

    # Remove from List 3 (Active VIP) anyone currently in List 3 who is NOT Active in sheet
    for email, contact in by_email.items():
        if LIST_VIP_ACTIVE in (contact.get("listIds") or []) and email not in active_vip_emails:
            remove_from_list[LIST_VIP_ACTIVE].add(email)

    return {
        "new_contacts": new_contacts,
        "add_to_list": {k: sorted(v) for k, v in add_to_list.items()},
        "remove_from_list": {k: sorted(v) for k, v in remove_from_list.items()},
        "skipped_blacklisted": sorted(set(skipped_blacklisted)),
    }


def apply_sync_plan(plan, api_key=None):
    """Apply a computed sync plan to Brevo using minimal API calls."""
    results = {
        "created": [],
        "added_to_lists": {},
        "removed_from_vip": [],
        "skipped_blacklisted": plan["skipped_blacklisted"],
        "errors": [],
    }

    for nc in plan["new_contacts"]:
        payload = {
            "email": nc["email"],
            "listIds": nc["listIds"],
            "updateEnabled": True,
        }
        if nc.get("name"):
            parts = nc["name"].split(None, 1)
            attrs = {"FIRSTNAME": parts[0]}
            if len(parts) > 1:
                attrs["LASTNAME"] = parts[1]
            payload["attributes"] = attrs
        st, res = brevo_request("POST", "contacts", payload, api_key=api_key)
        if st in (200, 201, 204):
            results["created"].append(nc["email"])
        else:
            results["errors"].append(f"Create {nc['email']}: {st} {res}")

    for list_id, emails in plan["add_to_list"].items():
        if not emails:
            continue
        st, res = brevo_request("POST", f"contacts/lists/{list_id}/contacts/add", {"emails": emails}, api_key=api_key)
        if st in (200, 201, 204):
            results["added_to_lists"][str(list_id)] = emails
        else:
            results["errors"].append(f"Add to list {list_id}: {st} {res}")

    for list_id, emails in plan["remove_from_list"].items():
        if not emails:
            continue
        st, res = brevo_request("POST", f"contacts/lists/{list_id}/contacts/remove", {"emails": emails}, api_key=api_key)
        if st in (200, 201, 204):
            results["removed_from_vip"] = emails
        else:
            results["errors"].append(f"Remove from list {list_id}: {st} {res}")

    return results


# --- FLAG-FIRST SPAM-BOT & LIST HEALTH AUDIT ---

def _domain_resolves(domain, cache):
    if domain in KNOWN_GOOD_DOMAINS:
        return True
    if domain in cache:
        return cache[domain]
    try:
        socket.getaddrinfo(domain, None)
        cache[domain] = True
    except socket.gaierror:
        cache[domain] = False
    except Exception:
        cache[domain] = True  # Don't false-flag on transient DNS errors
    return cache[domain]


def audit_contacts_flag_first(brevo_contacts, check_dns=True):
    """
    Flag-First spam-bot & deliverability audit across Brevo contacts.
    NEVER deletes or modifies any contact — only returns structured flags for Greg's review.
    """
    flagged = []
    dns_cache = {}
    all_emails = [(c.get("email") or "").strip().lower() for c in brevo_contacts if c.get("email")]

    # Build prefix map to spot potential duplicate addresses (e.g. joannariggs25 vs joannariggs278)
    alpha_prefix_groups = {}
    for em in all_emails:
        if "@" not in em:
            continue
        local = em.split("@", 1)[0]
        base = re.sub(r"[^a-z]", "", local)
        if len(base) >= 8:
            alpha_prefix_groups.setdefault(base, []).append(em)

    for c in brevo_contacts:
        email = (c.get("email") or "").strip().lower()
        if not email or "@" not in email:
            flagged.append({
                "email": email or f"ID:{c.get('id')}",
                "listIds": c.get("listIds") or [],
                "severity": "high",
                "category": "Invalid Format",
                "reason": "Missing or malformed email address",
                "suggestion": "Remove",
            })
            continue

        local, domain = email.split("@", 1)
        list_ids = c.get("listIds") or []

        # 1. Domain typo check
        if domain in COMMON_DOMAIN_TYPOS:
            fixed = f"{local}@{COMMON_DOMAIN_TYPOS[domain]}"
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "high",
                "category": "Domain Typo",
                "reason": f"Domain '{domain}' appears to be a typo of '{COMMON_DOMAIN_TYPOS[domain]}'",
                "suggestion": f"Fix to {fixed}",
            })
            continue

        # 2. Disposable / burner domain
        if domain in DISPOSABLE_DOMAINS:
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "high",
                "category": "Disposable Domain",
                "reason": f"'{domain}' is a known temporary/burner email provider",
                "suggestion": "Remove",
            })
            continue

        # 3. Test / placeholder email
        if any(tok in local for tok in ("testing", "test@", "fakeemail", "asdf", "qwerty", "noreply")) or local == "test":
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "high",
                "category": "Test / Placeholder",
                "reason": "Looks like a test or placeholder signup",
                "suggestion": "Remove",
            })
            continue

        # 4. Non-resolving custom domain
        if check_dns and not _domain_resolves(domain, dns_cache):
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "high",
                "category": "Unreachable Domain",
                "reason": f"Domain '{domain}' does not resolve in DNS",
                "suggestion": "Check for typo or remove",
            })
            continue

        # 5. Blacklisted (hard bounced or unsubscribed in Brevo)
        if c.get("emailBlacklisted"):
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "medium",
                "category": "Blacklisted / Bounced",
                "reason": "Blacklisted in Brevo (hard bounce or unsubscribe — Brevo already skips sending)",
                "suggestion": "Check for typo if bounced; keep blacklisted if unsubscribed",
            })
            continue

        # 6. Random alphanumeric bot pattern (e.g. auterqverre9mt@hotmail.com)
        if re.search(r"[a-z]{6,}\d+[a-z]{2,}$", local) or re.search(r"[bcdfghjklmnpqrstvwxz]{6,}", local):
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "medium",
                "category": "Suspected Bot",
                "reason": "Random alphanumeric / unusual character pattern",
                "suggestion": "Review & remove if unrecognized",
            })
            continue

        # 7. Possible duplicate signup
        base = re.sub(r"[^a-z]", "", local)
        peers = [p for p in alpha_prefix_groups.get(base, []) if p != email]
        if peers:
            flagged.append({
                "email": email,
                "listIds": list_ids,
                "severity": "low",
                "category": "Possible Duplicate",
                "reason": f"Matches similar subscriber(s): {', '.join(peers)}",
                "suggestion": "Keep the active one",
            })

    severity_rank = {"high": 0, "medium": 1, "low": 2}
    flagged.sort(key=lambda x: (severity_rank.get(x["severity"], 9), x["email"]))
    return flagged


# --- DATE & FORMATTING HELPERS ---

def ordinal_day(day):
    if 11 <= (day % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def format_long_date(dt):
    return f"{dt.strftime('%A')}, {dt.strftime('%B')} {ordinal_day(dt.day)}"


def format_short_date(dt):
    return f"{dt.strftime('%b')} {ordinal_day(dt.day)}"


def format_price(val):
    try:
        num = float(str(val).replace("$", "").strip())
        return f"${num:,.2f}"
    except Exception:
        s = str(val).strip()
        return s if s.startswith("$") else f"${s}"


def build_pickup_items(settings):
    """Build clean pickup/delivery schedule bullet items from Google Sheet Settings."""
    rows = []
    mapping = [
        ("WWS Pickup", settings.get("WWS (Pickup) Info")),
        ("8001 Woodmont (Front Desk Delivery)", settings.get("8001 Woodmont (Front desk delivery)")),
        ("Washington, DC (29th St NW)", settings.get("DC Pickup Windows")),
        ("Clarksburg Pickup", settings.get("Pickup Windows")),
    ]
    for label, value in mapping:
        text = str(value or "").strip()
        if text:
            rows.append((label, text))
    return rows


# --- HTML EMAIL TEMPLATES (MATCHING APPROVED CAMPAIGNS #71 & #72) ---

def render_vip_email_html(bake_dt, deadline_dt, menu_items, settings, is_monthly_dues=False):
    """Render VIP Bread Club email HTML (Monthly Dues for List 4 or Weekly Selection for List 3)."""
    month_name = bake_dt.strftime("%B")
    bake_long = format_long_date(bake_dt)
    bake_short = format_short_date(bake_dt)
    deadline_long = f"{format_long_date(deadline_dt)} @ 8:00 PM"
    weekly_note = str(settings.get("Weekly Note") or "").strip()

    included_rows = []
    premium_rows = []
    addon_rows = []
    for item in menu_items:
        if str(item.get("Status", "")).strip() != "Active":
            continue
        vip_flag = str(item.get("VIP", "")).strip().lower()
        if vip_flag == "no":
            continue
        name = escape(str(item.get("Item Name", "")).strip())
        tasting = escape(str(item.get("Tasting Notes", "")).strip())
        desc = escape(str(item.get("Description", "")).strip())
        tasting_html = f'<span style="display:block;font-size:0.88rem;color:#3d3530;margin-top:4px;">{tasting}</span>' if tasting else ""
        desc_html = f'<span class="item-desc">{("Ingredients: " + desc) if tasting and desc else desc}</span>' if desc else ""
        if vip_flag in ("add-on", "addon", "special", "extra"):
            price = escape(format_price(item.get("Price", "")))
            addon_rows.append(
                f'<tr><td style="padding-right: 12px;"><strong>{name}</strong>{tasting_html}{desc_html}</td>'
                f'<td align="right"><span class="tag-addon">{price} Add-on</span></td></tr>'
            )
        elif "multi-grain" in name.lower():
            premium_rows.append(
                f'<tr><td style="padding-right: 12px;"><strong>{name}</strong>{tasting_html}{desc_html}</td>'
                f'<td align="right"><span class="tag-upgrade">+$4.00 VIP Upgrade</span></td></tr>'
            )
        else:
            included_rows.append(
                f'<tr><td style="padding-right: 12px;"><strong>{name}</strong>{tasting_html}{desc_html}</td>'
                f'<td align="right"><span class="tag-included">Included</span></td></tr>'
            )

    pickup_html = "".join(
        f'<li style="margin-bottom: 5px;"><strong>{escape(lbl)}:</strong> {escape(val)}</li>'
        for lbl, val in build_pickup_items(settings)
    )

    note_block = (
        f'<p>{escape(weekly_note)}</p>'
        if weekly_note
        else ""
    )

    if is_monthly_dues:
        intro_html = (
            f"<p>Welcome to {escape(month_name)}! It&rsquo;s officially time to open the "
            f"<strong>{escape(month_name)} VIP Roster</strong>. Whether you&rsquo;re renewing your current spot "
            f"or ready to jump back in for the month, we&rsquo;d love to have fresh sourdough on your table every week.</p>"
        )
        dues_block = f"""
            <div class="dues-notice">
                <h3>{escape(month_name)} Monthly Dues</h3>
                <p style="margin: 0;">To lock in your guaranteed weekly loaf for {escape(month_name)}, please submit your <strong>$30.00</strong> flat-rate monthly dues via Venmo (<strong>@aiarabakery</strong>) or Zelle (<strong>{ZELLE_EMAIL}</strong>).</p>
                <a href="{VENMO_URL}" class="venmo-btn">Pay $30 with Venmo</a>
                <p style="font-size: 0.88rem; margin: 14px 0 0 0; color: #5d4037;">Already sent your {escape(month_name)} dues? Thank you&mdash;just lock in your loaf below! No Venmo? Zelle works great at <strong>{ZELLE_EMAIL}</strong>, or reply to pause this month.</p>
            </div>
        """
        value_block = """
            <div class="value-section">
                <h4>Why the VIP Bread Club is the best way to get your bread:</h4>
                <ul class="value-list">
                    <li><strong>Guaranteed Weekly Loaf:</strong> Skip the menu-drop rush&mdash;your loaf is reserved every week.</li>
                    <li><strong>Best Value:</strong> $30/month for your choice of loaf each week (significantly lower than retail pricing).</li>
                    <li><strong>Easy Upgrades:</strong> Switch to the Multi-grain Sandwich Loaf anytime for just +$4.</li>
                </ul>
            </div>
        """
        cta_label = f"Lock In Your {escape(bake_short)} Loaf"
        closing = f"Thank you so much for being part of our little micro-bakery community. I can&rsquo;t wait to bake for you this {escape(month_name)}!"
    else:
        intro_html = (
            "<p>The VIP portal is open for this week&rsquo;s bake! Make sure to lock in your loaf selection "
            "before the cutoff so we can get your dough started for its long cold-ferment.</p>"
        )
        dues_block = ""
        value_block = ""
        cta_label = "Lock In Your VIP Selection"
        closing = "Appreciate you all!"

    premium_section = ""
    if premium_rows:
        premium_section = f"""
            <h3 class="menu-category">Premium Selection</h3>
            <table class="menu-table">{''.join(premium_rows)}</table>
        """

    addon_section = ""
    if addon_rows:
        addon_section = f"""
            <h3 class="menu-category">Holiday Specials &amp; Add-ons (Not Included in Subscription)</h3>
            <table class="menu-table">{''.join(addon_rows)}</table>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link href="https://fonts.googleapis.com/css2?family=Lato:wght@400;700&family=Roboto+Slab:wght@400;700&display=swap" rel="stylesheet">
    <style>
        body {{ font-family: 'Lato', Helvetica, Arial, sans-serif; background-color: #f4f4f4; margin: 0; padding: 0; color: #333333; }}
        .container {{ max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 8px; overflow: hidden; box-shadow: 0 4px 10px rgba(0,0,0,0.1); }}
        .header {{ background-color: #5d4037; color: #ffffff; padding: 36px 20px; text-align: center; border-bottom: 4px solid #d4a373; }}
        .header .eyebrow {{ font-family: 'Roboto Slab', Georgia, serif; font-size: 1rem; color: #d4a373; text-transform: uppercase; letter-spacing: 2px; margin: 0 0 8px 0; font-weight: bold; }}
        .header h1 {{ font-family: 'Roboto Slab', Georgia, serif; margin: 0; font-size: 2.2rem; color: #ffffff; }}
        .header p {{ margin: 10px 0 0; text-transform: uppercase; letter-spacing: 2px; font-size: 0.8rem; color: #d4a373; font-weight: bold; }}
        .content {{ padding: 30px; line-height: 1.6; }}
        .dues-notice {{ background-color: #fdfaf5; padding: 24px; border: 1px solid #d4a373; border-radius: 6px; margin: 22px 0; text-align: center; }}
        .dues-notice h3 {{ margin: 0 0 10px 0; color: #5d4037; font-family: 'Roboto Slab', Georgia, serif; font-size: 1.3rem; }}
        .venmo-btn {{ display: inline-block; background-color: #008CFF; color: #ffffff !important; padding: 11px 22px; text-decoration: none; border-radius: 4px; font-weight: bold; font-size: 0.9rem; margin-top: 12px; }}
        .bake-box {{ text-align: center; border-top: 2px solid #fdfaf5; border-bottom: 2px solid #fdfaf5; padding: 18px 0; margin: 24px 0 16px 0; }}
        .bake-box h2 {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; margin: 0 0 6px 0; font-size: 1.4rem; }}
        .menu-category {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; border-bottom: 2px solid #d4a373; padding-bottom: 6px; margin: 22px 0 8px 0; font-size: 1.05rem; }}
        .menu-table {{ width: 100%; border-collapse: collapse; margin: 8px 0; }}
        .menu-table td {{ padding: 12px 0; border-bottom: 1px solid #eeeeee; vertical-align: top; }}
        .item-desc {{ display: block; font-size: 0.82rem; color: #666666; font-style: italic; margin-top: 3px; }}
        .tag-included {{ font-size: 0.75rem; color: #27ae60; font-weight: bold; text-transform: uppercase; white-space: nowrap; }}
        .tag-upgrade {{ font-size: 0.75rem; color: #c0392b; font-weight: bold; text-transform: uppercase; white-space: nowrap; }}
        .tag-addon {{ font-size: 0.75rem; color: #5d4037; background-color: #fdfaf5; border: 1px solid #d4a373; padding: 3px 7px; border-radius: 3px; font-weight: bold; text-transform: uppercase; white-space: nowrap; }}
        .btn {{ display: block; text-align: center; background-color: #5d4037; color: #ffffff !important; padding: 18px; text-decoration: none; font-weight: bold; border-radius: 4px; text-transform: uppercase; letter-spacing: 1.2px; margin: 26px 0; font-family: 'Roboto Slab', Georgia, serif; border: 2px solid #d4a373; }}
        .logistics {{ background-color: #fdfaf5; padding: 20px; border-left: 4px solid #d4a373; border-radius: 4px; font-size: 0.92rem; margin: 22px 0; }}
        .logistics h4 {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; margin: 0 0 10px 0; font-size: 1.05rem; }}
        .value-section {{ margin: 24px 0; }}
        .value-section h4 {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; margin-bottom: 10px; border-bottom: 1px solid #eeeeee; padding-bottom: 5px; }}
        .value-list {{ padding-left: 20px; margin: 0; font-size: 0.92rem; }}
        .value-list li {{ margin-bottom: 7px; }}
        .ethos {{ font-size: 0.85rem; line-height: 1.6; color: #666666; font-style: italic; text-align: center; padding: 18px; background-color: #fafafa; border-radius: 4px; margin-top: 28px; }}
        .footer {{ text-align: center; padding: 18px 20px; font-size: 0.8rem; color: #888888; border-top: 1px solid #eeeeee; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <div class="eyebrow">VIP Bread Club</div>
            <h1>Aiara Bakery</h1>
            <p>Artisan Sourdough &bull; Clarksburg, MD</p>
        </div>

        <div class="content">
            <p>Hello Bread Club Family,</p>
            {intro_html}
            {note_block}
            {dues_block}

            <div class="bake-box">
                <h2>This Week's Bake: {escape(bake_long)}</h2>
                <p style="margin: 0; font-size: 0.95rem; color: #c0392b; font-weight: bold;">Selection Deadline: {escape(deadline_long)}</p>
            </div>

            <h3 class="menu-category">Included in Your VIP Subscription</h3>
            <table class="menu-table">{''.join(included_rows)}</table>

            {premium_section}
            {addon_section}

            <a href="{VIP_URL}" class="btn">{cta_label}</a>

            <div class="logistics">
                <h4>This Week's Pickup &amp; Delivery Times</h4>
                <ul style="margin: 0; padding-left: 18px;">{pickup_html}</ul>
            </div>

            {value_block}

            <p>{closing}</p>
            <p style="margin-bottom: 0;">Warmly,</p>
            <p style="margin-top: 5px;"><strong>Greg</strong><br>Aiara Bakery</p>

            <div class="ethos">
                <strong>The Aiara Difference</strong><br>
                32&ndash;36 hour fermentation &bull; Zero preservatives &bull; 100% handmade &bull; Organic grains sourced from our partner farm in Virginia.
            </div>
        </div>
        <div class="footer">Aiara Bakery | Clarksburg, MD</div>
    </div>
</body>
</html>"""


def render_regular_email_html(bake_dt, deadline_dt, menu_items, settings, emphasize_subscription=False):
    """Render Regular Weekly Menu email HTML matching approved Campaign #72."""
    month_name = bake_dt.strftime("%B")
    bake_long = format_long_date(bake_dt)
    deadline_long = f"{format_long_date(deadline_dt)} @ 8:00 PM"
    weekly_note = str(settings.get("Weekly Note") or "").strip()

    menu_rows = []
    for item in menu_items:
        if str(item.get("Status", "")).strip() != "Active":
            continue
        name = escape(str(item.get("Item Name", "")).strip())
        tasting = escape(str(item.get("Tasting Notes", "")).strip())
        desc = escape(str(item.get("Description", "")).strip())
        price = escape(format_price(item.get("Price", "")))
        tasting_html = f'<span style="display:block;font-size:0.88rem;color:#3d3530;margin-top:4px;">{tasting}</span>' if tasting else ""
        desc_html = f'<span class="item-desc">{("Ingredients: " + desc) if tasting and desc else desc}</span>' if desc else ""
        menu_rows.append(
            f'<tr><td><strong>{name}</strong>{tasting_html}{desc_html}</td><td class="price">{price}</td></tr>'
        )

    pickup_html = "".join(
        f'<li style="margin-bottom: 5px;"><strong>{escape(lbl)}:</strong> {escape(val)}</li>'
        for lbl, val in build_pickup_items(settings)
    )

    note_block = f"<p>{escape(weekly_note)}</p>" if weekly_note else ""

    sub_spotlight_top = ""
    sub_box_bottom = ""
    if emphasize_subscription:
        sub_spotlight_top = f"""
            <div class="subscription-box">
                <div style="text-align: center;">
                    <span class="value-pill">Best Value &bull; {escape(month_name)} Spots Open</span>
                </div>
                <h3>Skip the Rush&mdash;Join the Monthly VIP Bread Club</h3>
                <p class="sub-price"><span>$30.00</span> / Month &bull; 1 Fresh Loaf Every Week</p>
                <p style="margin: 0 0 12px 0; font-size: 0.94rem; text-align: center; color: #555555;">Start {escape(month_name)} off with guaranteed artisan sourdough on your table every single week&mdash;and save significantly over weekly retail prices.</p>
                <ul class="sub-details">
                    <li><strong>Big Savings:</strong> Just <strong>$30/month</strong> for your weekly loaf of choice (compared to $8&ndash;$14 per loaf retail).</li>
                    <li><strong>Guaranteed Spot:</strong> Never miss a bake or race the 8:00 PM cutoff when popular loaves sell out.</li>
                    <li><strong>Your Choice Every Week:</strong> Pick your favorite loaf in our private VIP portal&mdash;or upgrade to the Multi-grain Sandwich Loaf anytime for just +$4.</li>
                    <li><strong>Simple &amp; Flexible:</strong> One flat monthly payment via Venmo or Zelle, and you can pause anytime.</li>
                </ul>
                <a href="{SITE_URL}" class="sub-cta">Join VIP When You Order Today</a>
                <p style="font-size: 0.84rem; text-align: center; font-style: italic; color: #666666; margin: 12px 0 0 0;">Just check the <strong>&ldquo;Make this a Monthly Subscription&rdquo;</strong> box at checkout to lock in your spot!</p>
            </div>
        """
    else:
        sub_box_bottom = f"""
            <div class="subscription-box" style="text-align: center; padding: 20px;">
                <h3 style="margin-top: 0;">Want Fresh Sourdough Every Week for $30/Month?</h3>
                <p style="margin: 0; font-size: 0.93rem;">Join the <strong>VIP Bread Club</strong> for guaranteed weekly loaves and big savings compared to $8&ndash;$14 per loaf retail. Just check <em>&ldquo;Make this a Monthly Subscription&rdquo;</em> at checkout!</p>
            </div>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link href="https://fonts.googleapis.com/css2?family=Lato:wght@400;700&family=Roboto+Slab:wght@400;700&display=swap" rel="stylesheet">
    <style>
        body {{ font-family: 'Lato', Helvetica, Arial, sans-serif; background-color: #f4f4f4; margin: 0; padding: 0; color: #333333; }}
        .container {{ max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 8px; overflow: hidden; box-shadow: 0 4px 10px rgba(0,0,0,0.1); }}
        .header {{ background-color: #5d4037; color: #ffffff; padding: 36px 20px; text-align: center; border-bottom: 4px solid #d4a373; }}
        .header h1 {{ font-family: 'Roboto Slab', Georgia, serif; margin: 0; font-size: 2.4rem; letter-spacing: 1px; color: #ffffff; }}
        .header p {{ margin: 10px 0 0; text-transform: uppercase; letter-spacing: 2px; font-size: 0.8rem; color: #d4a373; font-weight: bold; }}
        .content {{ padding: 30px; line-height: 1.6; }}
        .bake-info {{ text-align: center; border-top: 2px solid #fdfaf5; border-bottom: 2px solid #fdfaf5; padding: 18px 0; margin: 20px 0 24px 0; }}
        .bake-info h2 {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; margin: 0 0 6px 0; font-size: 1.45rem; }}
        .subscription-box {{ background-color: #fdfaf5; border: 2px solid #d4a373; border-radius: 8px; padding: 24px; margin: 24px 0; }}
        .value-pill {{ display: inline-block; background-color: #d4a373; color: #5d4037; font-weight: bold; font-size: 0.72rem; padding: 5px 14px; border-radius: 20px; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 10px; }}
        .subscription-box h3 {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; margin: 4px 0 6px 0; text-align: center; font-size: 1.35rem; }}
        .sub-price {{ text-align: center; margin: 0 0 14px 0; font-weight: bold; color: #5d4037; font-size: 1.25rem; font-family: 'Roboto Slab', Georgia, serif; }}
        .sub-price span {{ color: #d4a373; }}
        .sub-details {{ padding-left: 20px; margin: 12px 0 16px 0; font-size: 0.94rem; }}
        .sub-details li {{ margin-bottom: 8px; }}
        .sub-cta {{ display: block; text-align: center; background-color: #d4a373; color: #5d4037 !important; padding: 14px 18px; text-decoration: none; font-weight: bold; border-radius: 4px; text-transform: uppercase; letter-spacing: 1px; font-family: 'Roboto Slab', Georgia, serif; font-size: 0.92rem; }}
        .menu-heading {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; border-bottom: 2px solid #d4a373; padding-bottom: 6px; margin: 28px 0 10px 0; font-size: 1.15rem; }}
        .menu-table {{ width: 100%; border-collapse: collapse; margin: 8px 0 20px 0; }}
        .menu-table td {{ padding: 12px 0; border-bottom: 1px solid #eeeeee; vertical-align: top; }}
        .item-desc {{ display: block; font-size: 0.82rem; color: #666666; font-style: italic; margin-top: 3px; }}
        .price {{ text-align: right; font-weight: bold; color: #5d4037; white-space: nowrap; font-size: 1rem; padding-left: 12px; }}
        .btn {{ display: block; text-align: center; background-color: #5d4037; color: #ffffff !important; padding: 18px; text-decoration: none; font-weight: bold; border-radius: 4px; text-transform: uppercase; letter-spacing: 1.2px; margin: 22px 0; font-family: 'Roboto Slab', Georgia, serif; border: 2px solid #d4a373; }}
        .logistics {{ background-color: #fdfaf5; padding: 20px; border-left: 4px solid #d4a373; border-radius: 4px; font-size: 0.92rem; margin: 22px 0; }}
        .logistics h4 {{ font-family: 'Roboto Slab', Georgia, serif; color: #5d4037; margin: 0 0 10px 0; font-size: 1.05rem; }}
        .ethos {{ font-size: 0.85rem; line-height: 1.6; color: #666666; font-style: italic; text-align: center; padding: 18px; background-color: #fafafa; border-radius: 4px; margin-top: 28px; }}
        .footer {{ text-align: center; padding: 18px 20px; font-size: 0.8rem; color: #888888; border-top: 1px solid #eeeeee; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>Aiara Bakery</h1>
            <p>Artisan Sourdough &bull; Clarksburg, MD</p>
        </div>

        <div class="content">
            <p>Hello Neighbors,</p>
            <p>The oven is warming up! Our next bake is coming up this <strong>{escape(bake_long)}</strong>, and ordering is officially open.</p>
            {note_block}

            <div class="bake-info">
                <h2>Next Bake: {escape(bake_long)}</h2>
                <p style="margin: 0; font-size: 0.95rem; color: #c0392b; font-weight: bold;">Order Deadline: {escape(deadline_long)}</p>
            </div>

            {sub_spotlight_top}

            <h3 class="menu-heading">This Week's Menu</h3>
            <table class="menu-table">{''.join(menu_rows)}</table>

            <a href="{SITE_URL}" class="btn">Place Your Order</a>

            <div class="logistics">
                <h4>This Week's Pickup &amp; Delivery Schedule</h4>
                <ul style="margin: 0; padding-left: 18px;">{pickup_html}</ul>
            </div>

            {sub_box_bottom}

            <p style="font-size: 0.9rem;"><strong>Payment:</strong> Please submit Venmo (<strong>@aiarabakery</strong>) or Zelle (<strong>{ZELLE_EMAIL}</strong>) at the time of order. For cash payments, reply to this email.</p>

            <p style="margin-top: 22px; margin-bottom: 0;">Warmly,</p>
            <p style="margin-top: 5px;"><strong>Greg</strong><br>Aiara Bakery</p>

            <div class="ethos">
                <strong>The Aiara Difference</strong><br>
                32&ndash;36 hour fermentation &bull; Zero preservatives &bull; 100% handmade &bull; Organic grains sourced from our partner farm in Virginia.
            </div>
        </div>
        <div class="footer">Aiara Bakery | Clarksburg, MD</div>
    </div>
</body>
</html>"""


def resolve_preorder_pickup_window(logistics_choice, settings):
    """Look up this week's live pickup/delivery window in Settings for a Pre-Order customer's location."""
    choice = str(logistics_choice or "").strip()
    setting_key = LOGISTICS_SETTING_KEYS.get(choice)
    if not setting_key:
        return ""
    raw = str((settings or {}).get(setting_key) or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in ("n/a", "tbd", PREORDER_DETAILS_MARKER.lower(), choice.lower()):
        return ""
    windows = [w.strip() for w in raw.split(",") if w.strip()]
    return " / ".join(windows)


def render_preorder_followup_email_html(customer_name, bake_dt, order_summary, logistics_choice, pickup_window):
    """Render branded schedule confirmation email for customers who ordered during Pre-Order."""
    safe_name = escape((customer_name or "").strip())
    bake_long = format_long_date(bake_dt)
    safe_summary = escape((order_summary or "Your bread order").strip())
    safe_location = escape((logistics_choice or "").strip())
    safe_window = escape((pickup_window or "").strip())

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="font-family:Lato,Helvetica,Arial,sans-serif;background-color:#f4f4f4;margin:0;padding:20px;color:#333333;line-height:1.6;">
    <div style="max-width:600px;margin:0 auto;background-color:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e6d5c3;">
        <div style="background-color:#5d4037;color:#ffffff;padding:26px 24px;text-align:center;border-bottom:4px solid #d4a373;">
            <h2 style="margin:0;font-family:Georgia,serif;color:#ffffff;">Aiara Bakery</h2>
            <p style="margin:6px 0 0 0;color:#d4a373;font-size:0.82rem;text-transform:uppercase;letter-spacing:1.5px;font-weight:bold;">Pickup &amp; Delivery Schedule Update</p>
        </div>
        <div style="padding:26px 24px;">
            <p style="margin-top:0;">Hello{"" if not safe_name else " " + safe_name},</p>
            <p>Thank you for pre-ordering with Aiara Bakery! Our schedule for the <strong>{escape(bake_long)}</strong> bake is now set, and your order is on the bake list.</p>
            <div style="background:#fdfaf5;padding:18px 20px;border:1px solid #e6d5c3;border-left:4px solid #d4a373;border-radius:4px;margin:20px 0;">
                <h3 style="margin:0 0 10px 0;color:#5d4037;font-size:1.05rem;">Your Confirmed Schedule</h3>
                <p style="margin:0 0 6px 0;"><strong>Order:</strong> {safe_summary}</p>
                <p style="margin:0 0 6px 0;"><strong>Location:</strong> {safe_location}</p>
                <p style="margin:0;"><strong>Pickup / Delivery Window:</strong> {safe_window}</p>
            </div>
            <p style="font-size:0.93rem;color:#555555;">Need to adjust your pickup time or make a change to your order? Just reply directly to this email.</p>
            <p style="margin-bottom:0;">Warmly,<br><strong>Greg</strong><br>Aiara Bakery</p>
        </div>
    </div>
</body>
</html>"""


def send_preorder_schedule_followups(sheet, bake_dt, settings, api_key=None):
    """
    Find pending Pre-Order rows in `Orders` (Col F == 'TBD (Pre-Order)'), email each customer
    their confirmed pickup/delivery schedule (BCC Greg), and update `Orders!F` so they are
    never emailed twice.
    """
    results = {"sent": [], "skipped": [], "errors": []}
    try:
        orders_ws = sheet.worksheet("Orders")
    except Exception:
        return results

    rows_data = []
    if hasattr(orders_ws, "get_all_values"):
        values = orders_ws.get_all_values()
        if values and len(values) > 1:
            for idx, row in enumerate(values[1:], start=2):
                def cell(i):
                    return str(row[i]).strip() if i < len(row) else ""
                rows_data.append({
                    "row_num": idx,
                    "name": cell(1),
                    "email": cell(2).lower(),
                    "summary": cell(3),
                    "logistics": cell(4),
                    "details": cell(5),
                })
    else:
        for idx, rec in enumerate(orders_ws.get_all_records(), start=2):
            rows_data.append({
                "row_num": idx,
                "name": str(rec.get("Name") or "").strip(),
                "email": str(rec.get("Contact") or rec.get("Email") or "").strip().lower(),
                "summary": str(rec.get("Order Summary") or "").strip(),
                "logistics": str(rec.get("Logistics Choice") or rec.get("Delivery Method") or "").strip(),
                "details": str(rec.get("Details") or rec.get("Window") or "").strip(),
            })

    bake_short = format_short_date(bake_dt)
    marker_lower = PREORDER_DETAILS_MARKER.lower()

    for row in rows_data:
        if row["details"].lower() != marker_lower:
            continue
        email = row["email"]
        name = row["name"] or "Customer"
        logistics = row["logistics"]
        if not EMAIL_RE.match(email):
            results["skipped"].append({
                "row": row["row_num"],
                "name": name,
                "email": email,
                "logistics": logistics,
                "reason": "Missing or invalid email address",
            })
            continue

        window = resolve_preorder_pickup_window(logistics, settings)
        if not window:
            results["skipped"].append({
                "row": row["row_num"],
                "name": name,
                "email": email,
                "logistics": logistics,
                "reason": f"No pickup window configured yet in Settings for '{logistics}'",
            })
            continue

        html_body = render_preorder_followup_email_html(
            name,
            bake_dt,
            row["summary"],
            logistics,
            window,
        )
        subject = f"🍞 Your Pickup Schedule Is Set! ({bake_short} Bake)"
        try:
            st, res = send_transactional_email(
                subject,
                html_body,
                recipient=email,
                api_key=api_key,
                bcc=OWNER_EMAIL,
                timeout=10,
            )
            if st in (200, 201, 202, 204):
                orders_ws.update_cell(row["row_num"], 6, window)
                results["sent"].append({
                    "row": row["row_num"],
                    "name": name,
                    "email": email,
                    "logistics": logistics,
                    "window": window,
                })
            else:
                results["errors"].append(f"Pre-Order follow-up for {email}: HTTP {st} {res}")
        except Exception as e:
            results["errors"].append(f"Pre-Order follow-up for {email}: {e}")

    return results


def render_audit_report_html(bake_date_str, sync_results, flagged_contacts, created_campaigns, preorder_followups=None):
    """Render the Flag-First Weekly Audit & Sync Summary email sent to Greg."""
    camp_rows = "".join(
        f"<li><strong>{escape(c['label'])}</strong> &mdash; Brevo Draft <code>#{c['id']}</code> "
        f"(List {c['list_id']}, subject: <em>{escape(c['subject'])}</em>)</li>"
        for c in created_campaigns
    ) or "<li>No new drafts created (sync-only run).</li>"

    if flagged_contacts:
        flag_rows = "".join(
            f"<tr>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'><code>{escape(f['email'])}</code></td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(f['category'])}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'>{escape(f['reason'])}</td>"
            f"<td style='padding:8px;border-bottom:1px solid #eee;'><strong>{escape(f['suggestion'])}</strong></td>"
            f"</tr>"
            for f in flagged_contacts
        )
        flag_section = f"""
            <table style="width:100%;border-collapse:collapse;font-size:0.9rem;margin-top:10px;">
                <thead>
                    <tr style="background:#fdfaf5;text-align:left;">
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Email</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Flag</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Details</th>
                        <th style="padding:8px;border-bottom:2px solid #d4a373;">Suggested Action</th>
                    </tr>
                </thead>
                <tbody>{flag_rows}</tbody>
            </table>
        """
    else:
        flag_section = "<p style='color:#27ae60;font-weight:bold;'>All lists look clean — no suspected spam bots or typos found!</p>"

    created_count = len(sync_results.get("created") or [])
    removed_vip = sync_results.get("removed_from_vip") or []
    added_map = sync_results.get("added_to_lists") or {}
    errors = sync_results.get("errors") or []
    error_html = (
        f"<p style='color:#c0392b;'><strong>Sync Warnings:</strong> {escape('; '.join(errors))}</p>"
        if errors else ""
    )

    po = preorder_followups or {}
    po_sent = po.get("sent") or []
    po_skipped = po.get("skipped") or []
    po_errors = po.get("errors") or []
    preorder_section = ""
    if po_sent or po_skipped or po_errors:
        sent_items = "".join(
            f"<li><strong>{escape(x['name'])}</strong> ({escape(x['email'])}) &mdash; "
            f"{escape(x['logistics'])}: <em>{escape(x['window'])}</em> (Orders!F{x['row']} updated)</li>"
            for x in po_sent
        ) or "<li>None</li>"
        skipped_html = ""
        if po_skipped:
            sk_items = "".join(
                f"<li><strong>{escape(x['name'])}</strong> ({escape(x['email'])}) &mdash; {escape(x['reason'])}</li>"
                for x in po_skipped
            )
            skipped_html = f"<p style='color:#b36b00;margin-bottom:4px;'><strong>Needs Attention (Skipped):</strong></p><ul>{sk_items}</ul>"
        po_err_html = (
            f"<p style='color:#c0392b;'><strong>Errors:</strong> {escape('; '.join(po_errors))}</p>"
            if po_errors else ""
        )
        preorder_section = f"""
            <h3 style="color:#5d4037;">4. Pre-Order Schedule Follow-Up Emails ({len(po_sent)} sent)</h3>
            <ul>{sent_items}</ul>
            {skipped_html}
            {po_err_html}
        """

    return f"""<!DOCTYPE html>
<html>
<body style="font-family:Lato,Helvetica,Arial,sans-serif;color:#333;line-height:1.5;background:#f4f4f4;padding:20px;">
    <div style="max-width:680px;margin:0 auto;background:#fff;border-radius:8px;overflow:hidden;border:1px solid #ddd;">
        <div style="background:#5d4037;color:#fff;padding:22px 24px;border-bottom:4px solid #d4a373;">
            <h2 style="margin:0;">Aiara Bakery Weekly Automation Report</h2>
            <p style="margin:6px 0 0;color:#d4a373;font-size:0.9rem;">Bake Date: {escape(bake_date_str)} &bull; Flag-First Mode (No contacts deleted)</p>
        </div>
        <div style="padding:24px;">
            <h3 style="color:#5d4037;margin-top:0;">1. Draft Campaigns Created (Test Previews Sent Separately)</h3>
            <ul>{camp_rows}</ul>
            <p style="font-size:0.9rem;color:#555;">Nothing has been sent to subscribers. Review the separate <code>[TEST]</code> emails in your inbox, then send from Brevo (or message Antigravity for edits).</p>

            <h3 style="color:#5d4037;">2. Google Sheets &rarr; Brevo List Sync</h3>
            <ul>
                <li>New contacts created in Brevo: <strong>{created_count}</strong></li>
                <li>Existing contacts added to lists: <strong>{escape(json.dumps(added_map) if added_map else 'None')}</strong></li>
                <li>Paused VIPs moved out of Active List {LIST_VIP_ACTIVE} (kept in List {LIST_VIP_ALL}): <strong>{escape(', '.join(removed_vip) if removed_vip else 'None')}</strong></li>
                <li>Blacklisted contacts respected (not re-added): <strong>{len(sync_results.get('skipped_blacklisted') or [])}</strong></li>
            </ul>
            {error_html}

            <h3 style="color:#5d4037;">3. Flag-First Spam-Bot &amp; Deliverability Review ({len(flagged_contacts)} flagged)</h3>
            <p style="font-size:0.88rem;color:#666;margin-top:0;">No contacts were removed. Review the items below and clean up or fix typos in Brevo (or reply in chat).</p>
            {flag_section}
            {preorder_section}
        </div>
    </div>
</body>
</html>"""


# --- SHEET STATE HELPERS ---

def parse_bake_date(bake_date_str):
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(bake_date_str).strip(), fmt).replace(tzinfo=ZoneInfo("America/New_York"))
        except ValueError:
            continue
    return None


def upsert_setting_value(settings_ws, setting_name, value):
    """Update an existing row in the Settings tab, or append it if not present."""
    col_a = settings_ws.col_values(1)
    for idx, cell_val in enumerate(col_a, start=1):
        if str(cell_val).strip() == setting_name:
            settings_ws.update_cell(idx, 2, value)
            return
    settings_ws.append_row([setting_name, value], value_input_option="USER_ENTERED")


# --- MAIN PIPELINE ---

def run_weekly_pipeline(sheet, force=False, sync_only=False, api_key=None):
    """
    Main weekly automation pipeline:
    1. Reads Settings, Menu, Subscribers, and Bread Subscriptions from Google Sheets.
    2. Syncs Subscribers & Bread Subscriptions -> Brevo Lists 2, 3, 4.
    3. Runs Flag-First spam-bot & deliverability audit (read-only).
    4. If `Next Bake Date` has changed since `Last Drafted Bake Date` (and Store Status == Open,
       or force=True), creates BOTH VIP & Regular Brevo drafts, automatically notifies any
       pending Pre-Order customers of their confirmed pickup window, sends test previews + report
       to greg@aiarabakery.com, and updates `Last Drafted Bake Date` in Settings.
    """
    settings_ws = sheet.worksheet("Settings")
    settings_records = settings_ws.get_all_records()
    settings = {
        str(r["Setting Name"]).strip(): r["Value"]
        for r in settings_records
        if r.get("Setting Name")
    }

    next_bake_raw = str(settings.get("Next Bake Date", "")).strip()
    last_drafted_raw = str(settings.get("Last Drafted Bake Date", "")).strip()
    store_status = str(settings.get("Store Status", "")).strip()

    # Always sync Sheets -> Brevo first so Brevo lists stay fresh
    sheet_subscribers = sheet.worksheet("Subscribers").get_all_records()
    sheet_vips = sheet.worksheet("Bread Subscriptions").get_all_records()
    brevo_contacts = fetch_all_brevo_contacts(api_key=api_key)

    sync_plan = compute_sync_plan(sheet_subscribers, sheet_vips, brevo_contacts)
    sync_results = apply_sync_plan(sync_plan, api_key=api_key)

    # Re-fetch if new contacts were added so audit sees the full updated list
    if sync_results["created"]:
        brevo_contacts = fetch_all_brevo_contacts(api_key=api_key)

    if sync_only:
        return {
            "action": "sync_only",
            "next_bake_date": next_bake_raw,
            "sync": sync_results,
        }

    if not force:
        if not next_bake_raw:
            return {"action": "skipped", "reason": "Next Bake Date is empty", "sync": sync_results}
        if store_status.lower() != "open":
            return {"action": "skipped", "reason": f"Store Status is '{store_status}' (waiting for 'Open')", "sync": sync_results}
        if next_bake_raw == last_drafted_raw:
            return {"action": "skipped", "reason": f"Already drafted for {next_bake_raw}", "sync": sync_results}

    bake_dt = parse_bake_date(next_bake_raw)
    if not bake_dt:
        return {"action": "error", "reason": f"Could not parse Next Bake Date '{next_bake_raw}'", "sync": sync_results}

    # Extra safeguard: avoid duplicate drafts if a Brevo campaign for this bake date already exists
    if not force:
        st_recent, recent_body = brevo_request("GET", "emailCampaigns?limit=10&sort=desc", api_key=api_key)
        if st_recent == 200:
            date_markers = {
                f"{bake_dt.strftime('%b')} {bake_dt.day}, {bake_dt.year}".lower(),
                f"{format_short_date(bake_dt)}, {bake_dt.year}".lower(),
            }
            for camp in recent_body.get("campaigns", []):
                cname = (camp.get("name") or "").lower()
                if any(m in cname for m in date_markers):
                    upsert_setting_value(settings_ws, "Last Drafted Bake Date", next_bake_raw)
                    return {
                        "action": "skipped",
                        "reason": f"Existing Brevo campaign #{camp.get('id')} already matches {next_bake_raw}; recorded Last Drafted Bake Date.",
                        "sync": sync_results,
                    }

    deadline_dt = (bake_dt - timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    menu_items = sheet.worksheet("Menu").get_all_records()

    # First bake of the month (day 1-7) triggers Monthly VIP Dues (List 4) + Subscription Push (List 2 excl 4) once per month
    bake_month_key = bake_dt.strftime("%Y-%m")
    last_dues_month = str(settings.get("Last Monthly Dues Month", "")).strip()
    is_monthly_dues = (bake_dt.day <= 7) and (last_dues_month != bake_month_key)
    month_name = bake_dt.strftime("%B")
    bake_short = format_short_date(bake_dt)
    bake_year = bake_dt.strftime("%Y")

    vip_list_id = LIST_VIP_ALL if is_monthly_dues else LIST_VIP_ACTIVE
    regular_excl_id = LIST_VIP_ALL if is_monthly_dues else LIST_VIP_ACTIVE

    vip_campaign_name = (
        f"VIP Dues - {month_name} {bake_year}"
        if is_monthly_dues
        else f"VIP: Lock in your loaf - {bake_short}, {bake_year}"
    )
    vip_subject = (
        f"Warm Sourdough for {month_name} Mornings"
        if is_monthly_dues
        else f"VIP Bread Club: Lock in your loaf for {bake_short}!"
    )
    vip_preview = (
        f"Renew (or rejoin) your {month_name} VIP membership & lock in your {bake_short} loaf!"
        if is_monthly_dues
        else f"Selection deadline: {format_short_date(deadline_dt)} @ 8:00 PM"
    )
    vip_html = render_vip_email_html(bake_dt, deadline_dt, menu_items, settings, is_monthly_dues=is_monthly_dues)

    reg_campaign_name = f"Fresh Menu: Aiara Bakery Sourdough - {bake_short}, {bake_year}"
    reg_subject = (
        f"Fresh Sourdough for {month_name} (+ A Better Way to Get Your Bread)"
        if is_monthly_dues
        else f"This Week's Sourdough Menu ({bake_short} Bake)"
    )
    reg_preview = (
        f"Order by {deadline_dt.strftime('%A')} 8 PM for {bake_short} bake — or lock in a weekly loaf for $30/mo!"
        if is_monthly_dues
        else f"Orders due {deadline_dt.strftime('%A')} @ 8:00 PM for {bake_short} bake!"
    )
    reg_html = render_regular_email_html(
        bake_dt, deadline_dt, menu_items, settings, emphasize_subscription=is_monthly_dues
    )

    created_campaigns = []

    # Create VIP Draft Campaign in Brevo (NEVER auto-sent)
    st_vip, res_vip = brevo_request("POST", "emailCampaigns", {
        "name": vip_campaign_name,
        "subject": vip_subject,
        "previewText": vip_preview,
        "sender": {"name": SENDER_NAME, "email": SENDER_EMAIL},
        "type": "classic",
        "htmlContent": vip_html,
        "recipients": {"listIds": [vip_list_id]},
    }, api_key=api_key)
    if st_vip in (200, 201) and isinstance(res_vip, dict) and "id" in res_vip:
        created_campaigns.append({
            "label": "VIP Monthly Dues" if is_monthly_dues else "VIP Weekly",
            "id": res_vip["id"],
            "list_id": vip_list_id,
            "subject": vip_subject,
        })
        # Send instant transactional test preview to Greg
        send_transactional_email(f"[TEST - VIP Draft #{res_vip['id']}] {vip_subject}", vip_html, api_key=api_key)

    # Create Regular Draft Campaign in Brevo (NEVER auto-sent)
    st_reg, res_reg = brevo_request("POST", "emailCampaigns", {
        "name": reg_campaign_name,
        "subject": reg_subject,
        "previewText": reg_preview,
        "sender": {"name": SENDER_NAME, "email": SENDER_EMAIL},
        "type": "classic",
        "htmlContent": reg_html,
        "recipients": {"listIds": [LIST_REGULAR], "exclusionListIds": [regular_excl_id]},
    }, api_key=api_key)
    if st_reg in (200, 201) and isinstance(res_reg, dict) and "id" in res_reg:
        created_campaigns.append({
            "label": "Regular Weekly Menu",
            "id": res_reg["id"],
            "list_id": LIST_REGULAR,
            "subject": reg_subject,
        })
        # Send instant transactional test preview to Greg
        send_transactional_email(f"[TEST - Regular Draft #{res_reg['id']}] {reg_subject}", reg_html, api_key=api_key)

    # Automatically notify any pending Pre-Order customers once Store Status is Open with the new schedule
    preorder_followups = (
        send_preorder_schedule_followups(sheet, bake_dt, settings, api_key=api_key)
        if store_status.lower() == "open"
        else {"sent": [], "skipped": [], "errors": []}
    )

    # Run Flag-First bot audit and email summary to Greg
    flagged = audit_contacts_flag_first(brevo_contacts, check_dns=True)
    report_html = render_audit_report_html(
        next_bake_raw,
        sync_results,
        flagged,
        created_campaigns,
        preorder_followups=preorder_followups,
    )
    send_transactional_email(
        f"Aiara Bakery Weekly Drafts & List Audit ({bake_short})",
        report_html,
        api_key=api_key,
    )

    # Record that this bake date has been drafted so the trigger won't double-fire
    if created_campaigns:
        upsert_setting_value(settings_ws, "Last Drafted Bake Date", next_bake_raw)
        if is_monthly_dues:
            upsert_setting_value(settings_ws, "Last Monthly Dues Month", bake_month_key)

    return {
        "action": "drafted",
        "next_bake_date": next_bake_raw,
        "is_monthly_dues": is_monthly_dues,
        "campaigns": created_campaigns,
        "sync": sync_results,
        "flagged_count": len(flagged),
        "preorder_followups": preorder_followups,
    }
