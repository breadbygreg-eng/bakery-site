import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "api"))

import vip_auto_order as vao  # noqa: E402
import weekly_automation as wa  # noqa: E402

NY = ZoneInfo("America/New_York")


class FakeWorksheet:
    def __init__(self, headers=None, records=None):
        self.headers = list(headers or [])
        self.records = [dict(r) for r in (records or [])]
        self.updated_cells = []
        self.appended_rows = []

    def row_values(self, row_idx):
        if row_idx == 1:
            return list(self.headers)
        return []

    def col_values(self, col_idx):
        if col_idx < 1:
            return []
        header = self.headers[col_idx - 1] if col_idx <= len(self.headers) else None
        if not header:
            return []
        return [header] + [r.get(header, "") for r in self.records]

    def get_all_records(self):
        return [dict(r) for r in self.records]

    def get_all_values(self):
        rows = [list(self.headers)]
        for r in self.records:
            rows.append([r.get(h, "") for h in self.headers])
        return rows

    def update_cell(self, row, col, val):
        self.updated_cells.append((row, col, val))
        if row == 1:
            while len(self.headers) < col:
                self.headers.append("")
            self.headers[col - 1] = val
        elif row >= 2:
            rec_idx = row - 2
            if rec_idx < len(self.records) and col <= len(self.headers):
                self.records[rec_idx][self.headers[col - 1]] = val

    def append_row(self, values, value_input_option="USER_ENTERED"):
        self.appended_rows.append(list(values))


class FakeSheet:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        return self.tabs[name]


class TestVipAutoOrder(unittest.TestCase):
    def _make_base_sheet(self, extra_settings=None, subs=None, orders=None, menu=None, order_headers=None):
        settings_rows = [
            {"Setting Name": "Current Bake Start", "Value": "12/06/2026"},
            {"Setting Name": "Next Bake Date", "Value": "12/10/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "Pickup Windows", "Value": "Upon appointment only"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 12/11 at Pickup"},
            {"Setting Name": "DC Pickup Windows", "Value": "Saturday 12/12"},
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "Friday 12/11 at 4:00 PM"},
        ]
        if extra_settings:
            settings_rows.extend(extra_settings)

        settings_ws = FakeWorksheet(headers=["Setting Name", "Value"], records=settings_rows)
        subs_ws = FakeWorksheet(
            headers=["Name", "Email", "Status", "Last Date Paid", "Last Loaf", "Last Delivery"],
            records=subs or [],
        )
        headers = order_headers or [
            "Time Stamp", "Name", "Contact", "Order Summary", "Delivery Method",
            "Window", "Subscription", "Notes", "Order Total", "Payment Status",
        ]
        orders_ws = FakeWorksheet(headers=headers, records=orders or [])
        menu_ws = FakeWorksheet(
            headers=["Item Name", "Status"],
            records=menu if menu is not None else [
                {"Item Name": "Country Bread - Large", "Status": "Active"},
                {"Item Name": "100% Whole Wheat - Large", "Status": "Active"},
                {"Item Name": "Multi-grain Sandwich Loaf", "Status": "Active"},
                {"Item Name": "Farmers Bread", "Status": "Active"},
            ],
        )
        return FakeSheet({
            "Settings": settings_ws,
            "Bread Subscriptions": subs_ws,
            "Orders": orders_ws,
            "Menu": menu_ws,
        })

    def test_record_vip_last_order_creates_columns_and_updates_row(self):
        subs_ws = FakeWorksheet(
            headers=["Name", "Email", "Status", "Last Date Paid"],
            records=[
                {"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Status": "Active", "Last Date Paid": "12/01/2026"},
            ],
        )
        sheet = FakeSheet({"Bread Subscriptions": subs_ws})

        updated = vao.record_vip_last_order(
            sheet,
            "dsample@washingtonwaldorf.org",
            "1x Country Bread - Large ([SIZE UNKNOWN])",
            "WWS (Pickup)",
        )
        self.assertTrue(updated)
        self.assertEqual(subs_ws.headers, ["Name", "Email", "Status", "Last Date Paid", "Last Loaf", "Last Delivery"])
        self.assertEqual(subs_ws.records[0]["Last Loaf"], "1x Country Bread - Large")
        self.assertEqual(subs_ws.records[0]["Last Delivery"], "WWS (Pickup)")

    def test_caps_multi_loaf_and_cookie_orders_to_single_1x_loaf(self):
        # Directly test normalization helper on multi-loaf & cookie combos
        self.assertEqual(vao.normalize_single_vip_loaf("2x Farmers Bread"), "1x Farmers Bread")
        self.assertEqual(
            vao.normalize_single_vip_loaf("2x 100% Whole Wheat - Large, 1x Country Bread - Large"),
            "1x 100% Whole Wheat - Large",
        )
        self.assertEqual(
            vao.normalize_single_vip_loaf("1x 100% Whole Wheat - Large, 1x 100% Whole Rye Chocolate Chip Cookies - 6 ct."),
            "1x 100% Whole Wheat - Large",
        )
        self.assertEqual(
            vao.normalize_single_vip_loaf("1x 100% Whole Rye Chocolate Chip Cookies - 6 ct."),
            "",
        )

        # Even if Bread Subscriptions already has "2x Farmers Bread" stored, auto-order MUST cap it to "1x Farmers Bread"
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"}],
            subs=[
                {"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Status": "Active", "Last Loaf": "2x Farmers Bread", "Last Delivery": "WWS (Pickup)"},
            ],
        )
        vip_emails = []
        now = datetime(2026, 12, 8, 21, 5, tzinfo=NY)
        with patch.object(wa, "send_transactional_email"):
            res = vao.run_vip_auto_order(sheet, lambda s, r, n=None, **k: vip_emails.append(k), now_ny=now)

        self.assertEqual(res["action"], "auto_ordered")
        self.assertEqual(res["auto_ordered"][0]["loaf"], "1x Farmers Bread")
        self.assertEqual(vip_emails[0]["order_summary"], "1x Farmers Bread")
        self.assertEqual(sheet.worksheet("Orders").appended_rows[0][3], "1x Farmers Bread")
        # Also self-healed Bread Subscriptions cell from "2x Farmers Bread" -> "1x Farmers Bread"
        self.assertEqual(sheet.worksheet("Bread Subscriptions").records[0]["Last Loaf"], "1x Farmers Bread")

    def test_defaults_to_review_only_mode_emails_only_greg_and_never_orders(self):
        # Default (no VIP Auto-Order Mode row in Settings) -> Review Only!
        sheet = self._make_base_sheet(
            subs=[
                {"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Farmers Bread", "Last Delivery": "WWS (Pickup)"},
                {"Name": "Enrique", "Email": "enrique@example.com", "Status": "Active", "Last Loaf": "1x Multi-grain Sandwich Loaf", "Last Delivery": "8001 Woodmont (Front desk delivery)"},
            ],
            orders=[
                {"Time Stamp": "12/8/2026 6:15:00 PM", "Name": "Drew", "Contact": "drew@example.com", "Order Summary": "1x Farmers Bread", "Delivery Method": "WWS (Pickup)", "Window": "Friday 12/11 at Pickup"},
            ],
        )
        vip_emails = []
        greg_previews = []
        now = datetime(2026, 12, 8, 21, 5, tzinfo=NY)

        with patch.object(wa, "send_transactional_email", side_effect=lambda s, h, **k: greg_previews.append((s, h))):
            res = vao.run_vip_auto_order(sheet, lambda *a, **k: vip_emails.append(a), now_ny=now)

        self.assertEqual(res["action"], "review_only")
        self.assertEqual(res["mode"], "Review Only")
        self.assertEqual(res["auto_ordered_count"], 1)  # Enrique would be auto-ordered
        self.assertEqual(res["already_ordered_count"], 1)  # Drew already ordered
        # CRITICAL: ZERO VIP emails sent and ZERO rows added to Orders!
        self.assertEqual(len(vip_emails), 0)
        self.assertEqual(len(sheet.worksheet("Orders").appended_rows), 0)
        # Greg receives the [REVIEW ONLY] preview showing Enrique + Drew's exact parsed timestamp
        self.assertEqual(len(greg_previews), 1)
        subj, html = greg_previews[0]
        self.assertIn("[REVIEW ONLY]", subj)
        self.assertIn("Enrique", html)
        self.assertIn("12/08/2026 06:15 PM", html)
        # Settings records Review Only + Last Auto-Order Preview Bake Date (NOT Last Auto-Order Bake Date)
        self.assertIn(["VIP Auto-Order Mode", "Review Only"], sheet.worksheet("Settings").appended_rows)
        self.assertIn(["Last Auto-Order Preview Bake Date", "12/10/2026"], sheet.worksheet("Settings").appended_rows)

    def test_review_only_dedupes_preview_email_once_per_bake(self):
        sheet = self._make_base_sheet(
            extra_settings=[
                {"Setting Name": "VIP Auto-Order Mode", "Value": "Review Only"},
                {"Setting Name": "Last Auto-Order Preview Bake Date", "Value": "12/10/2026"},
            ],
            subs=[{"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Farmers Bread", "Last Delivery": "WWS (Pickup)"}],
        )
        now = datetime(2026, 12, 8, 22, 0, tzinfo=NY)
        res = vao.run_vip_auto_order(sheet, lambda *a, **k: None, now_ny=now)
        self.assertEqual(res["action"], "skipped")
        self.assertIn("preview already sent", res["reason"])

    def test_skips_before_one_hour_past_deadline(self):
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"}],
            subs=[{"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Country Bread - Large", "Last Delivery": "WWS (Pickup)"}],
        )
        sent = []
        now = datetime(2026, 12, 8, 20, 45, tzinfo=NY)
        res = vao.run_vip_auto_order(sheet, lambda *a, **k: sent.append((a, k)), now_ny=now)

        self.assertEqual(res["action"], "skipped")
        self.assertIn("1 hour past deadline", res["reason"])
        self.assertEqual(len(sent), 0)
        self.assertEqual(len(sheet.worksheet("Orders").appended_rows), 0)

    def test_skips_next_day_after_deadline_window_closes(self):
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"}],
            subs=[{"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Farmers Bread", "Last Delivery": "WWS (Pickup)"}],
        )
        sent = []
        now = datetime(2026, 12, 9, 21, 36, tzinfo=NY)
        res = vao.run_vip_auto_order(sheet, lambda *a, **k: sent.append((a, k)), now_ny=now)

        self.assertEqual(res["action"], "skipped")
        self.assertIn("already closed", res["reason"])
        self.assertEqual(len(sent), 0)

    def test_recognizes_real_time_stamp_header_and_12h_ampm_so_existing_orders_are_never_duplicated(self):
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"}],
            subs=[
                {"Name": "Lily", "Email": "yenelily@gmail.com", "Status": "Active", "Last Loaf": "", "Last Delivery": ""},
                {"Name": "Paige Black", "Email": "pblack@washingtonwaldorf.org", "Status": "Active", "Last Loaf": "", "Last Delivery": ""},
            ],
            orders=[
                {
                    "Time Stamp": "12/8/2026 9:38:19 PM",
                    "Name": "Lily",
                    "Contact": "yenelily@gmail.com",
                    "Order Summary": "1x Farmers Bread ([SIZE UNKNOWN])",
                    "Delivery Method": "Washington, DC 29th St NW",
                    "Window": "Friday 12/11",
                },
                {
                    "Time Stamp": "12/08/2026 21:49:24",
                    "Name": "Paige Black",
                    "Contact": "pblack@washingtonwaldorf.org",
                    "Order Summary": "1x Country Bread - Large ([SIZE UNKNOWN])",
                    "Delivery Method": "WWS (Pickup)",
                    "Window": "Friday 12/11 at Pickup",
                },
            ],
        )

        vip_emails = []
        now = datetime(2026, 12, 8, 21, 5, tzinfo=NY)
        with patch.object(wa, "send_transactional_email"):
            res = vao.run_vip_auto_order(sheet, lambda *a, **k: vip_emails.append((a, k)), now_ny=now)

        self.assertEqual(res["action"], "auto_ordered")
        self.assertEqual(res["auto_ordered_count"], 0)
        self.assertEqual(res["already_ordered_count"], 2)
        self.assertEqual(len(vip_emails), 0)
        self.assertEqual(len(sheet.worksheet("Orders").appended_rows), 0)
        lily_row = sheet.worksheet("Bread Subscriptions").records[0]
        self.assertEqual(lily_row["Last Loaf"], "1x Farmers Bread")
        self.assertEqual(lily_row["Last Delivery"], "Washington, DC 29th St NW")

    def test_auto_mode_and_live_override_order_missing_vips_with_fresh_window_and_backfill(self):
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Review Only"}],
            subs=[
                {"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Country Bread - Large", "Last Delivery": "WWS (Pickup)"},
                {"Name": "Enrique", "Email": "enrique@example.com", "Status": "Active", "Last Loaf": "1x Multi-grain Sandwich Loaf", "Last Delivery": "8001 Woodmont (Front desk delivery)"},
                {"Name": "Paige", "Email": "paige@example.com", "Status": "Active", "Last Loaf": "", "Last Delivery": ""},
                {"Name": "New VIP", "Email": "newvip@example.com", "Status": "Active", "Last Loaf": "", "Last Delivery": ""},
                {"Name": "Joshua", "Email": "joshua@example.com", "Status": "Paused", "Last Loaf": "1x Country Bread - Large", "Last Delivery": "Washington, DC 29th St NW"},
            ],
            orders=[
                {"Time Stamp": "12/07/2026 10:15:00", "Name": "Drew", "Contact": "drew@example.com", "Order Summary": "1x Country Bread - Large", "Delivery Method": "WWS (Pickup)", "Window": "Friday 12/11 at Pickup"},
                {"Time Stamp": "12/01/2026 14:00:00", "Name": "Paige", "Contact": "paige@example.com", "Order Summary": "1x 100% Whole Wheat - Large ([SIZE UNKNOWN])", "Delivery Method": "WWS (Pickup)", "Window": "Friday 12/4 at Pickup"},
            ],
        )

        vip_emails = []
        greg_summaries = []

        def fake_send_vip(subject, recipient, name=None, **kwargs):
            vip_emails.append({"subject": subject, "recipient": recipient, "name": name, **kwargs})

        now = datetime(2026, 12, 8, 21, 5, tzinfo=NY)
        # Explicit live=True executes even when Settings is Review Only (Greg clicked Run Now)
        with patch.object(wa, "send_transactional_email", side_effect=lambda s, h, **k: greg_summaries.append((s, h))):
            res = vao.run_vip_auto_order(sheet, fake_send_vip, now_ny=now, force=True, live=True)

        self.assertEqual(res["action"], "auto_ordered")
        self.assertEqual(res["auto_ordered_count"], 2)
        self.assertEqual(res["already_ordered_count"], 1)
        self.assertEqual(len(res["skipped_no_history"]), 1)

        enrique_email = next(e for e in vip_emails if e["recipient"] == "enrique@example.com")
        self.assertEqual(enrique_email["order_summary"], "1x Multi-grain Sandwich Loaf")
        self.assertEqual(enrique_email["logistics"], "8001 Woodmont (Front desk delivery)")
        self.assertEqual(enrique_email["logistics_details"], "Friday 12/11 at 4:00 PM")

        paige_email = next(e for e in vip_emails if e["recipient"] == "paige@example.com")
        self.assertEqual(paige_email["order_summary"], "1x 100% Whole Wheat - Large")
        self.assertEqual(paige_email["logistics"], "WWS (Pickup)")
        self.assertEqual(paige_email["logistics_details"], "Friday 12/11 at Pickup")

        appended = sheet.worksheet("Orders").appended_rows
        self.assertEqual(len(appended), 2)
        self.assertEqual(appended[0][9], "Paid (Pending $4)")
        self.assertEqual(appended[1][9], "Paid")

    def test_aborts_safely_if_orders_have_unparseable_timestamps(self):
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"}],
            subs=[{"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Country Bread - Large", "Last Delivery": "WWS (Pickup)"}],
            orders=[{"Time Stamp": "UNPARSEABLE_DATE", "Name": "Drew", "Contact": "drew@example.com", "Order Summary": "1x Farmers Bread", "Delivery Method": "WWS (Pickup)", "Window": "Friday 12/11"}],
        )
        alerts = []
        vip_emails = []
        now = datetime(2026, 12, 8, 21, 5, tzinfo=NY)
        with patch.object(wa, "send_transactional_email", side_effect=lambda s, h, **k: alerts.append(s)):
            res = vao.run_vip_auto_order(sheet, lambda *a, **k: vip_emails.append(a), now_ny=now)

        self.assertEqual(res["action"], "aborted")
        self.assertEqual(len(vip_emails), 0)
        self.assertEqual(len(sheet.worksheet("Orders").appended_rows), 0)
        self.assertEqual(len(alerts), 1)
        self.assertIn("Safety Alert", alerts[0])

    def test_dedupes_if_already_ran_for_bake_date(self):
        sheet = self._make_base_sheet(
            extra_settings=[
                {"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"},
                {"Setting Name": "Last Auto-Order Bake Date", "Value": "12/10/2026"},
            ],
            subs=[{"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Country Bread - Large", "Last Delivery": "WWS (Pickup)"}],
        )
        now = datetime(2026, 12, 8, 22, 0, tzinfo=NY)
        res = vao.run_vip_auto_order(sheet, lambda *a, **k: None, now_ny=now)
        self.assertEqual(res["action"], "skipped")
        self.assertIn("already processed", res["reason"])

    def test_dry_run_makes_no_writes_and_sends_no_emails(self):
        sheet = self._make_base_sheet(
            extra_settings=[{"Setting Name": "VIP Auto-Order Mode", "Value": "Auto"}],
            subs=[{"Name": "Drew", "Email": "drew@example.com", "Status": "Active", "Last Loaf": "1x Country Bread - Large", "Last Delivery": "WWS (Pickup)"}],
        )
        sent = []
        now = datetime(2026, 12, 8, 21, 10, tzinfo=NY)
        with patch.object(wa, "send_transactional_email", side_effect=lambda *a, **k: sent.append("greg")):
            res = vao.run_vip_auto_order(sheet, lambda *a, **k: sent.append("vip"), now_ny=now, dry_run=True)

        self.assertEqual(res["action"], "dry_run")
        self.assertEqual(res["auto_ordered_count"], 1)
        self.assertEqual(len(sent), 0)
        self.assertEqual(len(sheet.worksheet("Orders").appended_rows), 0)
        self.assertEqual(len(sheet.worksheet("Settings").appended_rows), 0)


if __name__ == "__main__":
    unittest.main()
