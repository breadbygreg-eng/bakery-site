import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "api"))

import index as app_mod  # noqa: E402
import weekly_automation as wa  # noqa: E402


class CountingWorksheet:
    def __init__(self, records=None, col2=None):
        self.records = list(records or [])
        self.col2 = list(col2 or [])
        self.get_all_records_calls = 0
        self.appended_rows = []
        self.updated_cells = []

    def get_all_records(self):
        self.get_all_records_calls += 1
        return list(self.records)

    def col_values(self, col_idx):
        return list(self.col2) if col_idx == 2 else []

    def append_row(self, values, value_input_option="USER_ENTERED", table_range=None):
        self.appended_rows.append(list(values))

    def update_cell(self, row, col, val):
        self.updated_cells.append((row, col, val))


class CountingSheet:
    def __init__(self, tabs):
        self.tabs = tabs
        self.worksheet_calls = {}

    def worksheet(self, name):
        self.worksheet_calls[name] = self.worksheet_calls.get(name, 0) + 1
        return self.tabs[name]


class TestPhase2EfficiencyAndPreOrder(unittest.TestCase):
    def setUp(self):
        app_mod._reset_sheet_cache()
        self.client = app_mod.app.test_client()

    def _base_menu(self):
        return [
            {
                "Item Name": "Country Bread - Large",
                "Description": "Organic wheat, water, salt",
                "Price": "11",
                "Status": "Active",
                "VIP": "Yes",
                "Remaining": "10",
            },
        ]

    def test_page_loads_read_settings_and_open_sheet_only_once(self):
        future_settings = [
            {"Setting Name": "Next Bake Date", "Value": "01/15/2099"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "Pickup Windows", "Value": "Saturday 1/16 10am"},
            {"Setting Name": "DC Pickup Windows", "Value": "Friday 1/15 3pm"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 1/15 at 3:00PM"},
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "Friday 1/15 at 4:00PM"},
        ]

        for route in ("/", "/early-access", "/vip"):
            settings_ws = CountingWorksheet(future_settings)
            menu_ws = CountingWorksheet(self._base_menu())
            sheet = CountingSheet({"Menu": menu_ws, "Settings": settings_ws})

            with patch.object(app_mod, "get_sheet", return_value=sheet) as mock_get_sheet:
                resp = self.client.get(route)

            self.assertEqual(resp.status_code, 200, f"Route {route} failed")
            self.assertEqual(mock_get_sheet.call_count, 1, f"{route} called get_sheet() more than once")
            self.assertEqual(settings_ws.get_all_records_calls, 1, f"{route} read Settings more than once")
            self.assertEqual(menu_ws.get_all_records_calls, 1, f"{route} read Menu more than once")

    def test_regular_checkout_plus_success_reads_settings_only_once_total(self):
        future_settings = [
            {"Setting Name": "Next Bake Date", "Value": "01/15/2099"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 1/15 at 3:00PM"},
        ]
        settings_ws = CountingWorksheet(future_settings)
        menu_ws = CountingWorksheet(self._base_menu())
        orders_ws = CountingWorksheet([])
        sheet = CountingSheet({"Menu": menu_ws, "Settings": settings_ws, "Orders": orders_ws})
        sent_emails = []

        with patch.object(app_mod, "get_sheet", return_value=sheet) as mock_get_sheet, \
             patch.object(app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: sent_emails.append((subj, rcpt, body))):
            resp = self.client.post("/submit", data={
                "name": "Sam Baker",
                "contact": "sam@example.com",
                "order_summary": "1x Country Bread - Large",
                "order_total": "11.00",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Friday 1/15 at 3:00PM",
                "notes": "",
            }, follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        # Across /submit + send_bakery_email() + redirected /success: ONLY 1 get_sheet() and 1 Settings read!
        self.assertEqual(mock_get_sheet.call_count, 1)
        self.assertEqual(settings_ws.get_all_records_calls, 1)
        self.assertEqual(orders_ws.appended_rows[0][5], "Friday 1/15 at 3:00PM")
        html_body = resp.get_data(as_text=True)
        self.assertIn("Friday 1/15 at 3:00PM", html_body)
        self.assertIn("January 13 at 8:00 PM", html_body)
        self.assertIn("Friday 1/15 at 3:00PM", sent_emails[0][2])
        self.assertIn("Orders close on January 13 at 8:00 PM.", sent_emails[0][2])

    def test_apply_gift_card_reuses_gift_cards_worksheet_handle(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        gc_ws = CountingWorksheet([{
            "Serial ID": "AB-001",
            "Recipient Name": "",
            "Initial Value": 25.0,
            "Total Redeemed": 0.0,
            "Remaining Balance": 25.0,
            "Status": "Active",
        }])
        log_ws = CountingWorksheet([])
        sheet = CountingSheet({"Gift Cards": gc_ws, "Gift Card Log": log_ws})

        res = app_mod.apply_gift_card_to_order(
            sheet,
            "AB-001",
            11.0,
            "Linda Chen",
            "linda@example.com",
            datetime(2026, 12, 20, 12, 0, tzinfo=ZoneInfo("America/New_York")),
            bake_date_str="12/22/2026",
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["recipient_registered"])
        self.assertEqual(sheet.worksheet_calls.get("Gift Cards"), 1)

    def test_get_sheet_caches_authorized_handle_across_warm_calls(self):
        fake_creds = MagicMock()
        fake_client = MagicMock()
        fake_spreadsheet = MagicMock()
        fake_client.open_by_key.return_value = fake_spreadsheet

        env = {
            "GOOGLE_SERVICE_ACCOUNT_JSON": json.dumps({"type": "service_account", "project_id": "test"}),
            "GOOGLE_SHEET_ID": "sheet-abc-123",
        }
        with patch.dict(os.environ, env, clear=False), \
             patch.object(app_mod.Credentials, "from_service_account_info", return_value=fake_creds) as mock_creds, \
             patch.object(app_mod.gspread, "authorize", return_value=fake_client) as mock_auth:
            s1 = app_mod.get_sheet()
            s2 = app_mod.get_sheet()

        self.assertIs(s1, fake_spreadsheet)
        self.assertIs(s2, fake_spreadsheet)
        self.assertEqual(mock_creds.call_count, 1)
        self.assertEqual(mock_auth.call_count, 1)
        self.assertEqual(fake_client.open_by_key.call_count, 1)

    def test_call_brevo_api_uses_unified_weekly_automation_client(self):
        with patch.dict(os.environ, {"BREVO_API_KEY": "live-key", "BACKUP_BCC_EMAIL": "greg@aiarabakery.com"}, clear=False), \
             patch.object(wa, "brevo_request", return_value=(201, {"messageId": "m1"})) as mock_req:
            status = app_mod.call_brevo_api("Hello", "buyer@example.com", "<p>Receipt</p>")

        self.assertEqual(status, 201)
        mock_req.assert_called_once()
        method, path, payload = mock_req.call_args.args
        self.assertEqual(method, "POST")
        self.assertEqual(path, "smtp/email")
        self.assertEqual(payload["to"], [{"email": "buyer@example.com"}])
        self.assertEqual(payload["bcc"], [{"email": "greg@aiarabakery.com"}])
        self.assertEqual(mock_req.call_args.kwargs.get("timeout"), 8)

    def test_preorder_hides_pickup_dates_on_site_orders_success_and_confirmation_email(self):
        # Past deadline (Next Bake Date in the past) -> automatic Pre-Order mode
        past_settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/22/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "Pickup Windows", "Value": "Wednesday 12/23 upon appointment"},
            {"Setting Name": "DC Pickup Windows", "Value": "Friday 12/25 3:00 PM"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Wednesday 12/23 at 3:00PM"},
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "Wednesday 12/23 at 4:00 PM"},
        ]
        orders_ws = CountingWorksheet([])
        sheet = CountingSheet({
            "Menu": CountingWorksheet(self._base_menu()),
            "Settings": CountingWorksheet(past_settings),
            "Orders": orders_ws,
        })

        # 1. Homepage in Pre-Order mode keeps the location dropdown but hides all current-week dates/times
        with patch.object(app_mod, "get_sheet", return_value=sheet):
            home_resp = self.client.get("/")
        self.assertEqual(home_resp.status_code, 200)
        home_html = home_resp.get_data(as_text=True)
        self.assertIn("Next Schedule Drops Friday", home_html)
        self.assertIn('name="logistics"', home_html)
        self.assertIn("Clarksburg Resident (Pickup)", home_html)
        self.assertIn("Washington, DC 29th St NW", home_html)
        self.assertIn("WWS (Pickup)", home_html)
        self.assertIn("8001 Woodmont (Front desk delivery)", home_html)
        # Current-week window dropdowns & date strings must NOT appear
        self.assertNotIn('id="pickupArea"', home_html)
        self.assertNotIn('id="dcArea"', home_html)
        self.assertNotIn('id="schoolArea"', home_html)
        self.assertNotIn('id="woodmontArea"', home_html)
        self.assertNotIn("Wednesday 12/23 at 3:00PM", home_html)
        self.assertNotIn("Friday 12/25 3:00 PM", home_html)
        self.assertNotIn("Wednesday 12/23 at 4:00 PM", home_html)

        # 2. Submitting a late/Pre-Order order (even if a stale tab sends a current-week window) strips the stale date
        sent_emails = []
        with patch.object(app_mod, "get_sheet", return_value=sheet), \
             patch.object(app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: sent_emails.append((subj, rcpt, body))):
            submit_resp = self.client.post("/submit", data={
                "name": "Late Buyer",
                "contact": "late@example.com",
                "order_summary": "1x Country Bread - Large",
                "order_total": "11.00",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Wednesday 12/23 at 3:00PM",  # stale tab value must be ignored
                "notes": "Thanks!",
            }, follow_redirects=True)

        self.assertEqual(submit_resp.status_code, 200)
        # Orders sheet logs the chosen location, with TBD (Pre-Order) marker for automatic follow-up
        self.assertEqual(orders_ws.appended_rows[0][4], "WWS (Pickup)")
        self.assertEqual(orders_ws.appended_rows[0][5], "TBD (Pre-Order)")

        # Confirmation page keeps location, hides current-week window & expired deadline
        succ_html = submit_resp.get_data(as_text=True)
        self.assertIn("WWS (Pickup)", succ_html)
        self.assertIn("next</strong> upcoming bake day", succ_html)
        self.assertNotIn("Wednesday 12/23 at 3:00PM", succ_html)
        self.assertNotIn("TBD (Pre-Order)", succ_html)
        self.assertNotIn("Window:", succ_html)
        self.assertNotIn("Orders for this bake close on", succ_html)

        # Confirmation email keeps location, hides current-week window & expired deadline
        email_subject, _, email_html = sent_emails[0]
        self.assertIn("Pre-Order Received", email_subject)
        self.assertIn("WWS (Pickup)", email_html)
        self.assertIn("Next week's pickup schedule will be shared when the new menu drops.", email_html)
        self.assertNotIn("Wednesday 12/23 at 3:00PM", email_html)
        self.assertNotIn("TBD (Pre-Order)", email_html)
        self.assertNotIn("Window:", email_html)
        self.assertNotIn("Orders close on", email_html)

    def test_weekly_pipeline_sends_preorder_schedule_followups_and_deduplicates(self):
        class StatefulOrdersWorksheet:
            def __init__(self, rows):
                self.rows = [list(r) for r in rows]
                self.updated_cells = []

            def get_all_values(self):
                return [list(r) for r in self.rows]

            def update_cell(self, row, col, val):
                self.updated_cells.append((row, col, val))
                self.rows[row - 1][col - 1] = val

        class SettingsWorksheet(CountingWorksheet):
            def col_values(self, col_idx):
                return ["Setting Name"] + [r["Setting Name"] for r in self.records]

        settings_ws = SettingsWorksheet([
            {"Setting Name": "Next Bake Date", "Value": "01/02/2027"},
            {"Setting Name": "Last Drafted Bake Date", "Value": "12/22/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Saturday 1/2 at 3:00 PM"},
            # Deliberately unconfigured placeholder (repeats location name) -> must be skipped safely!
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "8001 Woodmont (Front desk delivery)"},
        ])
        orders_ws = StatefulOrdersWorksheet([
            ["Time Stamp", "Name", "Contact", "Order Summary", "Logistics Choice", "Details"],
            # Row 2: already-scheduled older order -> must NEVER be emailed
            ["12/14/2026 10:00:00", "Old Buyer", "old@example.com", "1x Farmers Bread", "WWS (Pickup)", "Friday 12/18 at Pickup"],
            # Row 3: pending Pre-Order with valid WWS window -> MUST be emailed & updated
            ["12/23/2026 07:13:40", "Jane Preorder", "jane@example.com", "1x Country Bread - Large", "WWS (Pickup)", "TBD (Pre-Order)"],
            # Row 4: pending Pre-Order with unconfigured Woodmont window -> MUST be skipped & reported to Greg
            ["12/23/2026 08:00:00", "Justin Willits", "justin@example.com", "1x Farmers Bread", "8001 Woodmont (Front desk delivery)", "TBD (Pre-Order)"],
        ])
        sheet = CountingSheet({
            "Settings": settings_ws,
            "Subscribers": CountingWorksheet([]),
            "Bread Subscriptions": CountingWorksheet([]),
            "Menu": CountingWorksheet(self._base_menu()),
            "Orders": orders_ws,
        })

        smtp_sent = []

        def fake_brevo(method, path, payload=None, api_key=None, timeout=15):
            if path.startswith("contacts?"):
                return 200, {"contacts": []}
            if path.startswith("emailCampaigns?"):
                return 200, {"campaigns": []}
            if method == "POST" and path == "emailCampaigns":
                return 201, {"id": 101}
            if method == "POST" and path == "smtp/email":
                smtp_sent.append(payload)
                return 201, {"messageId": "ok"}
            raise AssertionError(f"Unexpected Brevo call: {method} {path}")

        with patch.object(wa, "brevo_request", side_effect=fake_brevo):
            res1 = wa.run_weekly_pipeline(sheet, force=False, api_key="test")

        po = res1["preorder_followups"]
        self.assertEqual(len(po["sent"]), 1)
        self.assertEqual(po["sent"][0]["email"], "jane@example.com")
        self.assertEqual(po["sent"][0]["window"], "Saturday 1/2 at 3:00 PM")
        self.assertEqual(len(po["skipped"]), 1)
        self.assertEqual(po["skipped"][0]["email"], "justin@example.com")
        # Orders!F3 updated from TBD (Pre-Order) -> confirmed schedule; F4 left as TBD (Pre-Order)
        self.assertEqual(orders_ws.rows[2][5], "Saturday 1/2 at 3:00 PM")
        self.assertEqual(orders_ws.rows[3][5], "TBD (Pre-Order)")

        # Verify Jane's email has BCC Greg + exact schedule, and Greg's audit report lists both sent & skipped
        jane_emails = [p for p in smtp_sent if p["to"] == [{"email": "jane@example.com"}]]
        self.assertEqual(len(jane_emails), 1)
        self.assertEqual(jane_emails[0]["bcc"], [{"email": "greg@aiarabakery.com"}])
        self.assertIn("Saturday 1/2 at 3:00 PM", jane_emails[0]["htmlContent"])
        self.assertIn("1x Country Bread - Large", jane_emails[0]["htmlContent"])

        audit_emails = [p for p in smtp_sent if "Weekly Drafts & List Audit" in p["subject"]]
        self.assertEqual(len(audit_emails), 1)
        self.assertIn("Pre-Order Schedule Follow-Up Emails (1 sent)", audit_emails[0]["htmlContent"])
        self.assertIn("Jane Preorder", audit_emails[0]["htmlContent"])
        self.assertIn("Justin Willits", audit_emails[0]["htmlContent"])

        # Second run (even with force=True) must NOT re-email Jane!
        smtp_sent.clear()
        with patch.object(wa, "brevo_request", side_effect=fake_brevo):
            res2 = wa.run_weekly_pipeline(sheet, force=True, api_key="test")
        self.assertEqual(len(res2["preorder_followups"]["sent"]), 0)
        self.assertEqual([p for p in smtp_sent if p["to"] == [{"email": "jane@example.com"}]], [])


if __name__ == "__main__":
    unittest.main()
