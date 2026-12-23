import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "api"))

import bakery_config as cfg  # noqa: E402
import index as app_mod  # noqa: E402
import vip_auto_order as vao  # noqa: E402
import weekly_automation as wa  # noqa: E402


class FakeWorksheet:
    def __init__(self, headers=None, records=None):
        self.headers = list(headers or [])
        self.records = [dict(r) for r in (records or [])]
        self.updated_cells = []
        self.appended_rows = []

    def row_values(self, row_idx):
        return list(self.headers) if row_idx == 1 else []

    def get_all_records(self):
        return [dict(r) for r in self.records]

    def get_all_values(self):
        rows = [list(self.headers)]
        for r in self.records:
            rows.append([r.get(h, "") for h in self.headers])
        return rows

    def update_cell(self, row, col, val):
        self.updated_cells.append((row, col, val))

    def append_row(self, values, value_input_option="USER_ENTERED"):
        self.appended_rows.append(list(values))


class FakeSheet:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        return self.tabs[name]


class TestPhase3SingleSourceConfig(unittest.TestCase):
    def setUp(self):
        self.client = app_mod.app.test_client()

    def test_pickup_locations_and_cutoff_rules_stay_in_sync_across_all_modules(self):
        expected_options = {loc["option"] for loc in cfg.PICKUP_LOCATIONS}
        self.assertEqual(set(wa.LOGISTICS_SETTING_KEYS.keys()), expected_options)
        self.assertEqual(set(vao.LOGISTICS_SETTING_KEYS.keys()), expected_options)
        self.assertTrue(expected_options.issubset(set(app_mod.LOGISTICS_MAP.keys())))

        # Unified date parsing & 2-days-prior 8:00 PM America/New_York cutoff
        bake_dt = cfg.parse_sheet_date("01/15/2027")
        self.assertEqual(bake_dt, wa.parse_bake_date("01/15/2027"))
        deadline_dt, deadline_text = cfg.compute_bake_deadline(bake_dt)
        self.assertEqual(deadline_dt, datetime(2027, 1, 13, 20, 0, tzinfo=cfg.NY_TZ))
        self.assertEqual(deadline_text, "January 13 at 8:00 PM")

        # Currency helpers
        self.assertEqual(cfg.parse_price("$1,250.50"), 1250.5)
        self.assertEqual(cfg.format_currency("$15"), "15.00")
        self.assertEqual(cfg.format_price("15"), "$15.00")

    def test_storefront_and_vip_render_pickup_locations_from_single_config(self):
        menu = [{"Item Name": "Country Bread - Large", "Description": "Wheat", "Price": "11", "Status": "Active", "VIP": "Yes", "Remaining": "5"}]
        settings = [
            {"Setting Name": "Next Bake Date", "Value": "01/15/2099"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "Pickup Windows", "Value": "By appointment"},
            {"Setting Name": "DC Pickup Windows", "Value": "Friday 1/15 3pm"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 1/15 at Pickup"},
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "Friday 1/15 at 4pm"},
        ]
        sheet = FakeSheet({"Menu": FakeWorksheet(records=menu), "Settings": FakeWorksheet(records=settings)})

        with patch.object(app_mod, "get_sheet", return_value=sheet):
            home_html = self.client.get("/").get_data(as_text=True)
            vip_html = self.client.get("/vip").get_data(as_text=True)

        for html_body in (home_html, vip_html):
            self.assertIn("PICKUP_AREA_MAP", html_body)
            for loc in cfg.PICKUP_LOCATIONS:
                self.assertIn(loc["option"], html_body)
                self.assertIn(f'id="{loc["area_id"]}"', html_body)
                self.assertIn(f'name="{loc["field_name"]}"', html_body)

    def test_vip_auto_order_excludes_non_cookie_menu_addons(self):
        addon_names = ["Sourdough Cinnamon Rolls - 4 pk", "Holiday Panettone"]
        self.assertEqual(
            vao.normalize_single_vip_loaf("1x Sourdough Cinnamon Rolls - 4 pk, 1x Farmers Bread", addon_names=addon_names),
            "1x Farmers Bread",
        )
        self.assertEqual(
            vao.normalize_single_vip_loaf("2x Holiday Panettone", addon_names=addon_names),
            "",
        )

        # End-to-end auto-order backfill ignores non-cookie VIP=Add-on items from Menu
        sheet = FakeSheet({
            "Settings": FakeWorksheet(
                headers=["Setting Name", "Value"],
                records=[
                    {"Setting Name": "Current Bake Start", "Value": "01/05/2027"},
                    {"Setting Name": "Next Bake Date", "Value": "01/09/2027"},
                    {"Setting Name": "Store Status", "Value": "Open"},
                    {"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"},
                    {"Setting Name": "WWS (Pickup) Info", "Value": "Saturday 1/9 at 3:00 PM"},
                ],
            ),
            "Bread Subscriptions": FakeWorksheet(
                headers=["Name", "Email", "Status", "Last Date Paid", "Last Loaf", "Last Delivery"],
                records=[
                    {"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Date Paid": "01/01/2027", "Last Loaf": "", "Last Delivery": ""},
                ],
            ),
            "Orders": FakeWorksheet(
                headers=["Time Stamp", "Name", "Contact", "Order Summary", "Logistics Choice", "Details"],
                records=[
                    {
                        "Time Stamp": "01/02/2027 10:00:00",
                        "Name": "Drew",
                        "Contact": "drew@example.com",
                        "Order Summary": "1x Sourdough Cinnamon Rolls - 4 pk, 1x Farmers Bread",
                        "Logistics Choice": "WWS (Pickup)",
                        "Details": "Saturday 1/2 at 3:00 PM",
                    },
                ],
            ),
            "Menu": FakeWorksheet(
                headers=["Item Name", "Status", "VIP"],
                records=[
                    {"Item Name": "Farmers Bread", "Status": "Active", "VIP": "Yes"},
                    {"Item Name": "Sourdough Cinnamon Rolls - 4 pk", "Status": "Active", "VIP": "Add-on"},
                ],
            ),
        })

        now = datetime(2027, 1, 7, 21, 10, tzinfo=cfg.NY_TZ)
        with patch.object(wa, "send_transactional_email"):
            res = vao.run_vip_auto_order(sheet, lambda *a, **k: None, now_ny=now, dry_run=True)

        self.assertEqual(res["action"], "dry_run")
        self.assertEqual(res["auto_ordered_count"], 1)
        self.assertEqual(res["auto_ordered"][0]["loaf"], "1x Farmers Bread")

    def test_weekly_sync_reads_live_subscribers_email_phone_header_explicitly(self):
        sheet_subs = [
            {"Timestamp": "12/20/2026 09:00:00", "Email/Phone": "liveheader@example.com", "Notes": "referred by friend@other.com", "Status": "Active"},
            {"Timestamp": "12/20/2026 09:05:00", "Email/Phone": "unsub@example.com", "Status": "Unsubscribed"},
        ]
        plan = wa.compute_sync_plan(sheet_subs, [], [])
        emails = [c["email"] for c in plan["new_contacts"]]
        self.assertEqual(emails, ["liveheader@example.com"])


if __name__ == "__main__":
    unittest.main()
