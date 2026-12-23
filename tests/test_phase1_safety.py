import io
import os
import sys
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "api"))

import index as app_mod  # noqa: E402
import weekly_automation as wa  # noqa: E402


class FakeWorksheet:
    def __init__(self, records=None, col2=None):
        self.records = list(records or [])
        self.col2 = list(col2 or [])
        self.appended_rows = []
        self.updated_cells = []

    def get_all_records(self):
        return list(self.records)

    def col_values(self, col_idx):
        return list(self.col2) if col_idx == 2 else []

    def append_row(self, values, value_input_option="USER_ENTERED", table_range=None):
        self.appended_rows.append(list(values))

    def update_cell(self, row, col, val):
        self.updated_cells.append((row, col, val))


class FakeSheet:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        return self.tabs[name]


class TestPhase1SafetyFixes(unittest.TestCase):
    def setUp(self):
        self.client = app_mod.app.test_client()

    def test_unified_zelle_email_and_club_name_across_emails_and_templates(self):
        bake_dt = wa.parse_bake_date("12/10/2026")
        deadline_dt = wa.parse_bake_date("12/08/2026")
        menu = [
            {"Item Name": "Country Bread - Large", "Description": "Wheat", "Price": "11", "Status": "Active", "VIP": "Yes"},
        ]
        settings = {"WWS (Pickup) Info": "Friday 12/11 at Pickup"}

        dues_html = wa.render_vip_email_html(bake_dt, deadline_dt, menu, settings, is_monthly_dues=True)
        reg_html = wa.render_regular_email_html(bake_dt, deadline_dt, menu, settings, emphasize_subscription=True)
        self.assertIn("breadbygreg@gmail.com", dues_html)
        self.assertNotIn("Zelle (<strong>greg@aiarabakery.com</strong>)", dues_html)
        self.assertNotIn("Zelle works great at <strong>greg@aiarabakery.com</strong>", dues_html)
        self.assertIn("Zelle (<strong>breadbygreg@gmail.com</strong>)", reg_html)
        self.assertNotIn("Zelle (<strong>greg@aiarabakery.com</strong>)", reg_html)

        captured = []
        with patch.object(app_mod, "call_brevo_api", side_effect=lambda s, r, h: captured.append((s, r, h))):
            app_mod.send_subscription_email("Welcome!", "alice@example.com", "Alice")
            app_mod.send_monthly_billing_email("alice@example.com", "Alice")
            app_mod.send_vip_email("VIP", "alice@example.com", "Alice", order_summary="1x Multi-grain Sandwich Loaf", upgrade_fee=4.0, total_due=4.0)
            app_mod.send_gift_card_purchase_email("alice@example.com", "Alice", ["AB-011-7K4M"], 25.0, 1, 25.0)

        # Subscription welcome uses official "VIP Bread Club"
        self.assertIn("VIP Bread Club", captured[0][2])
        self.assertNotIn("VIP Carb Club", captured[0][2])
        # Monthly billing, VIP surcharge, and gift card emails all use breadbygreg@gmail.com
        for _, _, html_body in captured[1:]:
            self.assertIn("breadbygreg@gmail.com", html_body)

        # Success and VIP success templates render breadbygreg@gmail.com
        with patch.object(app_mod, "get_settings_dict", return_value={"Next Bake Date": "12/22/2026"}):
            succ_html = self.client.get("/success?name=Alice&total=11.00&order_summary=1x+Country+Bread").get_data(as_text=True)
        vip_succ_html = self.client.get("/vip-success?name=Alice&order_summary=1x+Multi-grain+Sandwich+Loaf&total_due=4.00&upgrade_fee=4.00").get_data(as_text=True)
        self.assertIn("breadbygreg@gmail.com", succ_html)
        self.assertIn("breadbygreg@gmail.com", vip_succ_html)

    def test_task_endpoints_fail_closed_without_cron_secret(self):
        task_paths = (
            "/tasks/monthly-billing-blast?dry_run=1",
            "/tasks/weekly-check?sync_only=1",
            "/tasks/sync-lists",
            "/tasks/vip-auto-order?dry_run=1",
        )
        # Unset CRON_SECRET -> must return 401 Unauthorized on every task route
        with patch.dict(os.environ, {"CRON_SECRET": ""}, clear=False):
            for path in task_paths:
                resp = self.client.post(path)
                self.assertEqual(resp.status_code, 401, f"Expected 401 for {path} when CRON_SECRET unset")

        # Set CRON_SECRET -> wrong token fails, Bearer header & token query param succeed
        fake_sheet = FakeSheet({"Bread Subscriptions": FakeWorksheet([])})
        with patch.dict(os.environ, {"CRON_SECRET": "super-secret-123"}, clear=False), \
             patch.object(app_mod, "get_sheet", return_value=fake_sheet):
            self.assertEqual(self.client.post("/tasks/monthly-billing-blast?dry_run=1").status_code, 401)
            self.assertEqual(
                self.client.post(
                    "/tasks/monthly-billing-blast?dry_run=1",
                    headers={"Authorization": "Bearer wrong-secret"},
                ).status_code,
                401,
            )
            self.assertEqual(
                self.client.post(
                    "/tasks/monthly-billing-blast?dry_run=1",
                    headers={"Authorization": "Bearer super-secret-123"},
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post("/tasks/monthly-billing-blast?dry_run=1&token=super-secret-123").status_code,
                200,
            )

    def test_call_brevo_api_sets_timeout_and_logs_http_errors(self):
        mock_resp = MagicMock()
        mock_resp.status = 201
        mock_resp.read.return_value = b'{"messageId":"abc"}'
        mock_resp.__enter__.return_value = mock_resp

        with patch.dict(os.environ, {"BREVO_API_KEY": "test-key"}, clear=False), \
             patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
            status = app_mod.call_brevo_api("Subj", "customer@example.com", "<p>Hi</p>")
        self.assertEqual(status, 201)
        self.assertEqual(mock_open.call_args.kwargs.get("timeout"), 8)

        # Missing API key returns None cleanly without calling urlopen
        with patch.dict(os.environ, {"BREVO_API_KEY": ""}, clear=False), \
             patch("urllib.request.urlopen") as mock_open:
            self.assertIsNone(app_mod.call_brevo_api("Subj", "customer@example.com", "<p>Hi</p>"))
            mock_open.assert_not_called()

        # HTTPError logs status and body cleanly and returns None
        http_err = urllib.error.HTTPError(
            url="https://api.brevo.com/v3/smtp/email",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=io.BytesIO(b'{"code":"invalid_parameter","message":"Invalid email"}'),
        )
        printed = []
        with patch.dict(os.environ, {"BREVO_API_KEY": "test-key"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=http_err), \
             patch("builtins.print", side_effect=lambda msg: printed.append(msg)):
            self.assertIsNone(app_mod.call_brevo_api("Subj", "bad@example.com", "<p>Hi</p>"))
        self.assertTrue(any("400" in line and "invalid_parameter" in line for line in printed))

    def test_server_side_validation_closed_store_and_friendly_error_pages(self):
        # 1. /submit missing fields (no crash on missing contact, returns 400 branded HTML)
        for payload in (
            {"name": "Alice"},  # missing contact
            {"name": "", "contact": "alice@example.com", "order_summary": "1x Loaf", "logistics": "WWS (Pickup)"},
            {"name": "Alice", "contact": "not-an-email", "order_summary": "1x Loaf", "logistics": "WWS (Pickup)"},
            {"name": "Alice", "contact": "alice@example.com", "order_summary": "", "logistics": "WWS (Pickup)"},
            {"name": "Alice", "contact": "alice@example.com", "order_summary": "1x Loaf", "logistics": ""},
        ):
            resp = self.client.post("/submit", data=payload)
            self.assertEqual(resp.status_code, 400)
            html_body = resp.get_data(as_text=True)
            self.assertIn("Aiara Bakery", html_body)
            self.assertNotIn("NoneType", html_body)

        # 2. /submit blocked when Store Status == Closed
        closed_orders = FakeWorksheet([])
        closed_sheet = FakeSheet({
            "Settings": FakeWorksheet([
                {"Setting Name": "Store Status", "Value": "Closed"},
                {"Setting Name": "Next Bake Date", "Value": "12/22/2026"},
            ]),
            "Orders": closed_orders,
        })
        with patch.object(app_mod, "get_sheet", return_value=closed_sheet):
            closed_resp = self.client.post("/submit", data={
                "name": "Alice",
                "contact": "alice@example.com",
                "order_summary": "1x Country Bread - Large",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Friday 3pm",
            })
        self.assertEqual(closed_resp.status_code, 400)
        self.assertIn("Ordering Is Currently Closed", closed_resp.get_data(as_text=True))
        self.assertEqual(len(closed_orders.appended_rows), 0)

        # 3. /vip-submit rejects missing fields cleanly with 400 branded HTML
        for payload in (
            {"name": "Drew"},
            {"name": "Drew", "contact": "drew@example.com", "order_summary": "", "logistics": "WWS (Pickup)"},
            {"name": "Drew", "contact": "drew@example.com", "order_summary": "1x Farmers Bread", "logistics": ""},
        ):
            resp = self.client.post("/vip-submit", data=payload)
            self.assertEqual(resp.status_code, 400)
            self.assertIn("Back to VIP Portal", resp.get_data(as_text=True))

        # 4. /subscribe rejects blank/invalid email with 400 branded HTML
        sub_bad = self.client.post("/subscribe", data={"email": "not-valid"})
        self.assertEqual(sub_bad.status_code, 400)
        self.assertIn("Invalid Email Address", sub_bad.get_data(as_text=True))

        # 5. Unexpected error on / returns 500 friendly page without leaking exception text
        with patch.object(app_mod, "get_sheet", side_effect=RuntimeError("SECRET_INTERNAL_TOKEN_XYZ")):
            err_resp = self.client.get("/")
        self.assertEqual(err_resp.status_code, 500)
        err_html = err_resp.get_data(as_text=True)
        self.assertIn("Temporarily Unavailable", err_html)
        self.assertNotIn("SECRET_INTERNAL_TOKEN_XYZ", err_html)

    def test_unsubscribe_link_url_encoded_and_billing_name_escaped(self):
        captured = []
        with patch.object(app_mod, "get_bake_settings", return_value=(None, None, "December 20 at 8:00 PM")), \
             patch.object(app_mod, "call_brevo_api", side_effect=lambda s, r, h: captured.append(h)):
            app_mod.send_bakery_email("jane+bread@gmail.com", name="Jane", total="11.00", order_summary="1x Country Bread")
            app_mod.send_monthly_billing_email("alice@example.com", '<script>alert("xss")</script>')

        self.assertIn("https://aiarabakery.com/unsubscribe?email=jane%2Bbread%40gmail.com", captured[0])
        self.assertNotIn("<script>alert", captured[1])
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", captured[1])

    def test_vip_submit_never_appends_size_unknown(self):
        menu = [{"Item Name": "Farmers Bread", "Price": "12", "Status": "Active", "VIP": "Yes", "Remaining": "5"}]
        settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/22/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Wednesday 12/23 at 3:00PM"},
        ]
        # Live Bread Subscriptions schema has NO Size column
        vip_ws_no_size = FakeWorksheet([
            {"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Status": "Active"},
        ])
        orders_ws = FakeWorksheet([])
        fake_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(settings),
            "Orders": orders_ws,
            "Bread Subscriptions": vip_ws_no_size,
        })

        with patch.object(app_mod, "get_sheet", return_value=fake_sheet), \
             patch.object(app_mod.vip_auto_order, "record_vip_last_order"), \
             patch.object(app_mod, "call_brevo_api"):
            resp = self.client.post("/vip-submit", data={
                "name": "Drew Sample",
                "contact": "dsample@washingtonwaldorf.org",
                "order_summary": "1x Farmers Bread",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Wednesday 12/23 at 3:00PM",
            })

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(orders_ws.appended_rows[0][3], "1x Farmers Bread")
        self.assertNotIn("SIZE UNKNOWN", orders_ws.appended_rows[0][3])


if __name__ == "__main__":
    unittest.main()
