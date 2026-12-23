"""
Single source of truth for Aiara Bakery configuration, pickup locations,
pricing constants, cutoff rules, and shared date/currency helpers.

Imported by `api/index.py`, `api/weekly_automation.py`, and `api/vip_auto_order.py`
so updating a pickup location, fee, email address, or cutoff rule happens in one place.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import re

# --- TIMEZONE & ORDER CUTOFF RULES ---
NY_TZ = ZoneInfo("America/New_York")
DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d")
CUTOFF_DAYS_BEFORE_BAKE = 2
CUTOFF_HOUR = 20  # 8:00 PM America/New_York

# --- BRAND, PAYMENT & SUBSCRIPTION CONSTANTS ---
BAKERY_NAME = "Aiara Bakery"
CLUB_NAME = "VIP Bread Club"
SENDER_NAME = "Aiara Bakery"
SENDER_EMAIL = "greg@aiarabakery.com"
OWNER_EMAIL = "greg@aiarabakery.com"
SUPPORT_EMAIL = "greg@aiarabakery.com"
ZELLE_EMAIL = "breadbygreg@gmail.com"
VENMO_HANDLE = "@aiarabakery"
VENMO_URL = "https://venmo.com/aiarabakery"
SITE_URL = "https://aiarabakery.com"
VIP_URL = "https://aiarabakery.com/vip"

VIP_MONTHLY_PRICE = 30.00
MULTIGRAIN_KEYWORD = "multi-grain"
MULTIGRAIN_UPGRADE_FEE = 4.00
VIP_ADDON_VALUES = frozenset({"add-on", "addon", "special", "extra"})

PREORDER_DETAILS_MARKER = "TBD (Pre-Order)"

# --- PICKUP LOCATIONS (SINGLE SOURCE OF TRUTH) ---
# Order here controls the dropdown order on storefront (/) and VIP portal (/vip).
# `email_order` controls the bullet order in weekly Brevo emails.
PICKUP_LOCATIONS = [
    {
        "option": "Clarksburg Resident (Pickup)",
        "field_name": "pickup_window",
        "area_id": "pickupArea",
        "window_label": "Clarksburg Window",
        "email_label": "Clarksburg Pickup",
        "setting_key": "Pickup Windows",
        "list_key": "window_list",
        "email_order": 4,
    },
    {
        "option": "Washington, DC 29th St NW",
        "field_name": "dc_pickup_window",
        "area_id": "dcArea",
        "window_label": "DC Window",
        "email_label": "Washington, DC (29th St NW)",
        "setting_key": "DC Pickup Windows",
        "list_key": "dc_window_list",
        "email_order": 3,
    },
    {
        "option": "WWS (Pickup)",
        "field_name": "wws_pickup_window",
        "area_id": "schoolArea",
        "window_label": "WWS Window",
        "email_label": "WWS Pickup",
        "setting_key": "WWS (Pickup) Info",
        "list_key": "wws_window_list",
        "email_order": 1,
    },
    {
        "option": "8001 Woodmont (Front desk delivery)",
        "field_name": "woodmont_window",
        "area_id": "woodmontArea",
        "window_label": "Woodmont Window",
        "email_label": "8001 Woodmont (Front Desk Delivery)",
        "setting_key": "8001 Woodmont (Front desk delivery)",
        "list_key": "woodmont_window_list",
        "email_order": 2,
    },
]

# Derived mappings — always stay in sync with PICKUP_LOCATIONS automatically
LOGISTICS_FIELD_MAP = {loc["option"]: loc["field_name"] for loc in PICKUP_LOCATIONS}
LOGISTICS_SETTING_KEYS = {loc["option"]: loc["setting_key"] for loc in PICKUP_LOCATIONS}
WINDOW_SETTING_PAIRS = [(loc["list_key"], loc["setting_key"]) for loc in PICKUP_LOCATIONS]
EMAIL_PICKUP_LOCATIONS = sorted(PICKUP_LOCATIONS, key=lambda loc: loc["email_order"])


def populate_pickup_windows(settings, hide_windows=False):
    """Split Settings pickup-window strings into template lists (or empty lists when hidden)."""
    for list_key, setting_key in WINDOW_SETTING_PAIRS:
        if hide_windows:
            settings[list_key] = []
        elif settings.get(setting_key):
            settings[list_key] = [w.strip() for w in str(settings[setting_key]).split(",") if w.strip()]
        else:
            settings[list_key] = []
    return settings


# --- SHARED DATE, CUTOFF & PRICING HELPERS ---

def parse_sheet_date(raw_date):
    """Parse MM/DD/YYYY, MM/DD/YY, or YYYY-MM-DD into an America/New_York midnight datetime."""
    cleaned = str(raw_date or "").strip()
    if not cleaned:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=NY_TZ)
        except ValueError:
            continue
    return None


def compute_bake_deadline(bake_dt):
    """Return (deadline_dt, formatted_deadline_text) for a given bake datetime in America/New_York."""
    deadline_dt = (bake_dt - timedelta(days=CUTOFF_DAYS_BEFORE_BAKE)).replace(
        hour=CUTOFF_HOUR, minute=0, second=0, microsecond=0
    )
    deadline_text = f"{deadline_dt.strftime('%B')} {deadline_dt.day} at 8:00 PM"
    return deadline_dt, deadline_text


def parse_price(value):
    """Safely parse a dollar string or number (e.g. '$15.00', '1,200') into a float."""
    try:
        return float(str(value or "0").replace("$", "").replace(",", "").strip())
    except (ValueError, TypeError):
        return 0.0


def format_currency(value, default="0.00"):
    """Format a currency amount safely to two decimal places without leading '$'."""
    if value is None:
        return default
    cleaned = str(value).strip().lstrip("$").replace(",", "")
    try:
        return f"{float(cleaned):.2f}"
    except (ValueError, TypeError):
        return default


def format_price(value):
    """Format a currency amount with leading '$' and comma separators (e.g. '$15.00')."""
    try:
        num = float(str(value).replace("$", "").replace(",", "").strip())
        return f"${num:,.2f}"
    except (ValueError, TypeError):
        s = str(value).strip()
        return s if s.startswith("$") else f"${s}"


def has_multigrain_upgrade(text):
    """Return True when the item name or summary includes the Multi-grain VIP upgrade."""
    return MULTIGRAIN_KEYWORD in str(text or "").lower()


def is_vip_addon_item(item):
    """Return True when a Menu row is a full-price VIP Add-on (not included in subscription)."""
    return str((item or {}).get("VIP", "")).strip().lower() in VIP_ADDON_VALUES


def is_placeholder_window(value):
    """Return True for empty, N/A, TBD, or Pre-Order placeholder pickup window values."""
    clean = str(value or "").strip().lower()
    return clean in ("", "n/a", "tbd", PREORDER_DETAILS_MARKER.lower())


def clean_item_name(raw_part):
    """Strip a leading 'Nx ' quantity prefix from an order item fragment."""
    part = str(raw_part or "").strip()
    m = re.match(r"^\d+\s*x\s+(.+)$", part, re.IGNORECASE)
    return m.group(1).strip() if m else part
