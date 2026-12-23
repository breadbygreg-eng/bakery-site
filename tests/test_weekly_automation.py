import os
import sys
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "api"))

import weekly_automation as wa  # noqa: E402


class FakeWorksheet:
    def __init__(self, records=None, col1=None):
        self.records = records or []
        self.col1 = col1 or [r.get("Setting Name", "") for r in self.records]
        self.updated_cells = []
        self.appended_rows = []

    def get_all_records(self):
        return list(self.records)

    def col_values(self, col_idx):
        return list(self.col1)

    def update_cell(self, row, col, val):
        self.updated_cells.append((row, col, val))

    def append_row(self, values, value_input_option="USER_ENTERED", table_range=None):
        self.appended_rows.append(values)


class FakeSheet:
    def __init__(self, tabs):
        self.tabs = tabs

    def worksheet(self, name):
        return self.tabs[name]


class TestWeeklyAutomation(unittest.TestCase):
    def test_compute_sync_plan_vip_active_paused_and_blacklisted(self):
        sheet_subs = [
            {"Email": "newcustomer@gmail.com", "Status": "Active"},
            {"Email": "holy_choi@yahoo.com", "Status": "Active"},
            {"Email": "inactive@gmail.com", "Status": "Unsubscribed"},
        ]
        sheet_vips = [
            {"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Status": "Active"},
            {"Name": "Paige Black", "Email": "pblack@washingtonwaldorf.org", "Status": "Active"},
            {"Name": "Joshua Bryant", "Email": "joshuambryant@icloud.com", "Status": "Paused"},
            {"Name": "Lily", "Email": "yenelily@gmail.com", "Status": "Paused"},
        ]
        brevo_contacts = [
            {"id": 8, "email": "dsample@washingtonwaldorf.org", "listIds": [2, 3, 4], "emailBlacklisted": False},
            {"id": 46, "email": "pblack@washingtonwaldorf.org", "listIds": [2, 4], "emailBlacklisted": False},
            {"id": 27, "email": "joshuambryant@icloud.com", "listIds": [2, 3, 4], "emailBlacklisted": False},
            {"id": 4, "email": "yenelily@gmail.com", "listIds": [2, 4], "emailBlacklisted": False},
            {"id": 70, "email": "holy_choi@yahoo.com", "listIds": [2], "emailBlacklisted": True},
        ]

        plan = wa.compute_sync_plan(sheet_subs, sheet_vips, brevo_contacts)

        # New customer queued for creation on List 2
        self.assertEqual(len(plan["new_contacts"]), 1)
        self.assertEqual(plan["new_contacts"][0]["email"], "newcustomer@gmail.com")
        self.assertEqual(plan["new_contacts"][0]["listIds"], [2])

        # Paige Black promoted to Active List 3
        self.assertEqual(plan["add_to_list"][3], ["pblack@washingtonwaldorf.org"])

        # Joshua Bryant (now Paused) removed from Active List 3, kept in List 4
        self.assertEqual(plan["remove_from_list"][3], ["joshuambryant@icloud.com"])

        # Blacklisted contact respected and skipped
        self.assertEqual(plan["skipped_blacklisted"], ["holy_choi@yahoo.com"])

    def test_audit_contacts_flag_first_catches_real_issues_without_false_positives(self):
        contacts = [
            {"id": 1, "email": "dschnepp@gmail.com", "listIds": [2], "emailBlacklisted": False},
            {"id": 2, "email": "pblack@washingtonwaldorf.org", "listIds": [2, 4], "emailBlacklisted": False},
            {"id": 3, "email": "testing@bread.com", "listIds": [2], "emailBlacklisted": False},
            {"id": 4, "email": "salocci@gmail.con", "listIds": [2], "emailBlacklisted": False},
            {"id": 5, "email": "vchang@washingtonwaldorf.com", "listIds": [2], "emailBlacklisted": False},
            {"id": 6, "email": "auterqverre9mt@hotmail.com", "listIds": [2], "emailBlacklisted": False},
            {"id": 7, "email": "westking77@yahoo.com", "listIds": [2], "emailBlacklisted": True},
        ]
        flagged = wa.audit_contacts_flag_first(contacts, check_dns=False)
        flagged_emails = {f["email"]: f for f in flagged}

        self.assertNotIn("dschnepp@gmail.com", flagged_emails)
        self.assertNotIn("pblack@washingtonwaldorf.org", flagged_emails)
        self.assertEqual(flagged_emails["testing@bread.com"]["category"], "Test / Placeholder")
        self.assertEqual(flagged_emails["salocci@gmail.con"]["suggestion"], "Fix to salocci@gmail.com")
        self.assertEqual(flagged_emails["vchang@washingtonwaldorf.com"]["suggestion"], "Fix to vchang@washingtonwaldorf.org")
        self.assertEqual(flagged_emails["auterqverre9mt@hotmail.com"]["category"], "Suspected Bot")
        self.assertEqual(flagged_emails["westking77@yahoo.com"]["category"], "Blacklisted / Bounced")

    def test_render_html_templates(self):
        bake_dt = wa.parse_bake_date("12/10/2026")
        deadline_dt = wa.parse_bake_date("12/08/2026")
        menu = [
            {"Item Name": "Country Bread - Large", "Description": "Sifted wheat", "Price": "11", "Status": "Active", "VIP": "Yes"},
            {"Item Name": "Multi-grain Sandwich Loaf", "Description": "Seeds", "Price": "15", "Status": "Active", "VIP": "Yes"},
            {"Item Name": "Hidden Loaf", "Description": "Hidden", "Price": "10", "Status": "Inactive", "VIP": "Yes"},
        ]
        settings = {
            "WWS (Pickup) Info": "Friday 12/11 at Pickup",
            "DC Pickup Windows": "Saturday 12/12",
            "Weekly Note": "Special holiday bake!",
        }

        vip_html = wa.render_vip_email_html(bake_dt, deadline_dt, menu, settings, is_monthly_dues=False)
        self.assertIn("Thursday, December 10th", vip_html)
        self.assertIn("Special holiday bake!", vip_html)
        self.assertIn("+$4.00 VIP Upgrade", vip_html)
        self.assertNotIn("Hidden Loaf", vip_html)
        self.assertNotIn("Monthly Dues", vip_html)

        dues_html = wa.render_vip_email_html(bake_dt, deadline_dt, menu, settings, is_monthly_dues=True)
        self.assertIn("December Monthly Dues", dues_html)
        self.assertIn("Pay $30 with Venmo", dues_html)

        reg_html = wa.render_regular_email_html(bake_dt, deadline_dt, menu, settings, emphasize_subscription=True)
        self.assertIn("$8&ndash;$14 per loaf retail", reg_html)
        self.assertIn("$11.00", reg_html)
        self.assertIn("Friday 12/11 at Pickup", reg_html)
        self.assertNotIn("Hidden Loaf", reg_html)

    def test_pipeline_skips_when_existing_brevo_campaign_matches_date(self):
        settings_ws = FakeWorksheet(
            records=[
                {"Setting Name": "Next Bake Date", "Value": "12/03/2026"},
                {"Setting Name": "Store Status", "Value": "Open"},
            ],
            col1=["Setting Name", "Next Bake Date", "Store Status"],
        )
        sheet = FakeSheet({
            "Settings": settings_ws,
            "Subscribers": FakeWorksheet([]),
            "Bread Subscriptions": FakeWorksheet([]),
            "Menu": FakeWorksheet([]),
        })

        def fake_brevo(method, path, payload=None, api_key=None, timeout=15):
            if path.startswith("contacts?"):
                return 200, {"contacts": []}
            if path.startswith("emailCampaigns?"):
                return 200, {"campaigns": [{"id": 72, "name": "Fresh Menu: Aiara Bakery Sourdough - Dec 3, 2026"}]}
            raise AssertionError(f"Unexpected call: {method} {path}")

        with patch.object(wa, "brevo_request", side_effect=fake_brevo):
            res = wa.run_weekly_pipeline(sheet, force=False, api_key="test")

        self.assertEqual(res["action"], "skipped")
        self.assertIn("#72", res["reason"])
        self.assertEqual(settings_ws.appended_rows, [["Last Drafted Bake Date", "12/03/2026"]])

    def test_pipeline_creates_drafts_and_sends_only_test_emails_to_owner(self):
        settings_ws = FakeWorksheet(
            records=[
                {"Setting Name": "Next Bake Date", "Value": "12/10/2026"},
                {"Setting Name": "Last Drafted Bake Date", "Value": "12/03/2026"},
                {"Setting Name": "Store Status", "Value": "Open"},
                {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 12/11 at Pickup"},
            ],
            col1=["Setting Name", "Next Bake Date", "Last Drafted Bake Date", "Store Status", "WWS (Pickup) Info"],
        )
        sheet = FakeSheet({
            "Settings": settings_ws,
            "Subscribers": FakeWorksheet([]),
            "Bread Subscriptions": FakeWorksheet([]),
            "Menu": FakeWorksheet([
                {"Item Name": "Country Bread - Large", "Description": "Sifted wheat", "Price": "11", "Status": "Active", "VIP": "Yes"},
            ]),
        })

        calls = []

        def fake_brevo(method, path, payload=None, api_key=None, timeout=15):
            calls.append((method, path, payload))
            if path.startswith("contacts?"):
                return 200, {"contacts": []}
            if path.startswith("emailCampaigns?"):
                return 200, {"campaigns": []}
            if method == "POST" and path == "emailCampaigns":
                return 201, {"id": 80 + len([c for c in calls if c[1] == "emailCampaigns"])}
            if method == "POST" and path == "smtp/email":
                # Verify EVERY transactional send goes ONLY to greg@aiarabakery.com
                self.assertEqual(payload["to"], [{"email": "greg@aiarabakery.com"}])
                return 201, {"messageId": "ok"}
            raise AssertionError(f"Unexpected call: {method} {path}")

        with patch.object(wa, "brevo_request", side_effect=fake_brevo):
            res = wa.run_weekly_pipeline(sheet, force=False, api_key="test")

        self.assertEqual(res["action"], "drafted")
        self.assertFalse(res["is_monthly_dues"])
        self.assertEqual(len(res["campaigns"]), 2)
        # Ensure sendNow was NEVER called!
        self.assertFalse(any("sendNow" in p for _, p, _ in calls))
        # Ensure 3 transactional emails sent to Greg (VIP test, Regular test, Audit report)
        smtp_calls = [c for c in calls if c[1] == "smtp/email"]
        self.assertEqual(len(smtp_calls), 3)
        # Ensure Last Drafted Bake Date updated to 12/10/2026 in row 3
        self.assertEqual(settings_ws.updated_cells, [(3, 2, "12/10/2026")])

    def test_has_paid_for_month(self):
        ref = wa.parse_bake_date("12/04/2026")
        self.assertTrue(wa.has_paid_for_month("12/01/2026", ref_dt=ref))
        self.assertTrue(wa.has_paid_for_month("11/30/2026", ref_dt=ref))
        self.assertFalse(wa.has_paid_for_month("11/02/2026", ref_dt=ref))
        self.assertFalse(wa.has_paid_for_month("", ref_dt=ref))

    def test_unsubscribe_brevo_contact_blacklists_existing_and_creates_if_missing(self):
        calls = []

        def fake_brevo(method, path, payload=None, api_key=None, timeout=15):
            calls.append((method, path, payload))
            if method == "PUT" and "missing" in path:
                return 404, {"code": "document_not_found"}
            return 204, {}

        with patch.object(wa, "brevo_request", side_effect=fake_brevo):
            wa.unsubscribe_brevo_contact("existing@example.com", api_key="test")
            wa.unsubscribe_brevo_contact("missing@example.com", api_key="test")

        self.assertEqual(calls[0][0], "PUT")
        self.assertEqual(calls[0][2], {"emailBlacklisted": True})
        self.assertEqual(calls[1][0], "PUT")
        self.assertEqual(calls[2][0], "POST")
        self.assertEqual(calls[2][2]["emailBlacklisted"], True)

    def test_monthly_dues_only_fires_once_per_month(self):
        settings_ws = FakeWorksheet(
            records=[
                {"Setting Name": "Next Bake Date", "Value": "12/06/2026"},
                {"Setting Name": "Last Drafted Bake Date", "Value": "12/03/2026"},
                {"Setting Name": "Last Monthly Dues Month", "Value": "2026-12"},
                {"Setting Name": "Store Status", "Value": "Open"},
            ],
            col1=["Setting Name", "Next Bake Date", "Last Drafted Bake Date", "Last Monthly Dues Month", "Store Status"],
        )
        sheet = FakeSheet({
            "Settings": settings_ws,
            "Subscribers": FakeWorksheet([]),
            "Bread Subscriptions": FakeWorksheet([]),
            "Menu": FakeWorksheet([
                {"Item Name": "Country Bread - Large", "Description": "Wheat", "Price": "11", "Status": "Active", "VIP": "Yes"},
            ]),
        })

        def fake_brevo(method, path, payload=None, api_key=None, timeout=15):
            if path.startswith("contacts?"):
                return 200, {"contacts": []}
            if path.startswith("emailCampaigns?"):
                return 200, {"campaigns": []}
            if method == "POST" and path == "emailCampaigns":
                return 201, {"id": 91}
            if method == "POST" and path == "smtp/email":
                return 201, {"messageId": "ok"}
            raise AssertionError(f"Unexpected call: {method} {path}")

        with patch.object(wa, "brevo_request", side_effect=fake_brevo):
            res = wa.run_weekly_pipeline(sheet, force=False, api_key="test")

        self.assertEqual(res["action"], "drafted")
        self.assertFalse(res["is_monthly_dues"])
        self.assertEqual(res["campaigns"][0]["list_id"], wa.LIST_VIP_ACTIVE)

    def test_render_html_templates_with_tasting_notes(self):
        bake_dt = wa.parse_bake_date("12/10/2026")
        deadline_dt = wa.parse_bake_date("12/08/2026")
        menu = [
            {
                "Item Name": "Farmers Bread",
                "Description": "Sifted Organic Wheat Flour, Water, Organic Whole Rye Flour",
                "Tasting Notes": "Chewy and spongy with an amazing crust.",
                "Price": "12",
                "Status": "Active",
                "VIP": "Yes",
            },
        ]
        settings = {"WWS (Pickup) Info": "Friday 12/11 at Pickup"}
        vip_html = wa.render_vip_email_html(bake_dt, deadline_dt, menu, settings)
        reg_html = wa.render_regular_email_html(bake_dt, deadline_dt, menu, settings)
        self.assertIn("Chewy and spongy with an amazing crust.", vip_html)
        self.assertIn("Ingredients: Sifted Organic Wheat Flour", vip_html)
        self.assertIn("Chewy and spongy with an amazing crust.", reg_html)
        self.assertIn("Ingredients: Sifted Organic Wheat Flour", reg_html)


class TestMenuPhotosAndTastingNotes(unittest.TestCase):
    def setUp(self):
        import index as app_mod  # noqa: E402
        self.app_mod = app_mod
        self.client = app_mod.app.test_client()

    def test_resolve_photo_url_and_enrich_menu_items(self):
        r = self.app_mod.resolve_photo_url
        self.assertEqual(r(""), "")
        self.assertEqual(r("country-bread.jpg"), "/static/images/country-bread.jpg")
        self.assertEqual(r("../secret/country-bread.jpg"), "/static/images/country-bread.jpg")
        self.assertEqual(r("/static/images/whole-wheat.jpg"), "/static/images/whole-wheat.jpg")
        self.assertEqual(r("https://example.com/loaf.jpg"), "https://example.com/loaf.jpg")

        items = [
            {"Item Name": "Country Bread - Large", "Description": "Flour, Water", "Tasting Notes": "Crisp crust", "Photo": "country-bread.jpg"},
            {"Item Name": "Farmers Bread", "Description": "Rye, Wheat", "Tasting Notes": "Chewy & spongy", "Photo": ""},
        ]
        enriched = self.app_mod.enrich_menu_items(items)
        self.assertEqual(enriched[0]["photo_url"], "/static/images/country-bread.jpg")
        self.assertEqual(enriched[0]["tasting_notes"], "Crisp crust")
        self.assertEqual(enriched[1]["photo_url"], "")
        self.assertEqual(enriched[1]["tasting_notes"], "Chewy & spongy")
        # Ensure original dicts were not mutated
        self.assertNotIn("photo_url", items[0])

    def test_home_and_vip_render_tasting_notes_photos_and_lightbox(self):
        fake_menu = [
            {
                "Item Name": "Country Bread - Large",
                "Description": "Sifted Wheat, Water, Salt",
                "Price": "11",
                "Status": "Active",
                "VIP": "Yes",
                "Remaining": "5",
                "Tasting Notes": "Airy open crumb with crackling crust.",
                "Photo": "country-bread.jpg",
            },
            {
                "Item Name": "Farmers Bread",
                "Description": "Sifted Wheat, Whole Rye, Water",
                "Price": "12",
                "Status": "Active",
                "VIP": "Yes",
                "Remaining": "4",
                "Tasting Notes": "Chewy and spongy with an amazing crust.",
                "Photo": "",
            },
        ]
        fake_settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/10/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "Pickup Windows", "Value": "By appointment"},
            {"Setting Name": "DC Pickup Windows", "Value": "Friday 12/11"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 12/11 at Pickup"},
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "Friday 12/11 at 4:00 PM"},
        ]
        fake_sheet = FakeSheet({
            "Menu": FakeWorksheet(fake_menu),
            "Settings": FakeWorksheet(fake_settings),
        })

        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet):
            home_resp = self.client.get("/")
            vip_resp = self.client.get("/vip")

        for resp in (home_resp, vip_resp):
            self.assertEqual(resp.status_code, 200)
            body = resp.get_data(as_text=True)
            self.assertIn("Airy open crumb with crackling crust.", body)
            self.assertIn("Chewy and spongy with an amazing crust.", body)
            self.assertIn("/static/images/country-bread.jpg", body)
            self.assertIn('id="photoLightbox"', body)
            # Only Country Bread has a photo; Farmers Bread renders without a broken thumbnail
            self.assertEqual(body.count('class="item-thumb-btn"'), 1)

    def test_static_images_and_bread_pile_served(self):
        for path in (
            "/static/images/country-bread.jpg",
            "/static/images/farmers-bread.jpg",
            "/static/images/whole-wheat.jpg",
            "/static/images/whole-wheat-sandwich.jpg",
            "/static/images/multigrain-sandwich.jpg",
            "/static/images/chocolate-cherry.jpg",
            "/static/images/artisan-boule.jpg",
            "/Bread_Pile.jpg",
        ):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, f"Failed to serve {path}")
            self.assertTrue(len(resp.data) > 10000)
            resp.close()

    def test_ensure_bread_subscription_row_appends_only_new_emails(self):
        class VipWorksheet(FakeWorksheet):
            def __init__(self, col2):
                super().__init__()
                self.col2 = col2
            def col_values(self, col_idx):
                return list(self.col2) if col_idx == 2 else []
            def append_row(self, values, value_input_option="USER_ENTERED", table_range=None):
                self.appended_rows.append((values, table_range))

        ws = VipWorksheet(["Email", "dsample@washingtonwaldorf.org"])
        sheet = FakeSheet({"Bread Subscriptions": ws})

        # Existing email (case-insensitive) -> skipped
        self.assertFalse(self.app_mod.ensure_bread_subscription_row(sheet, "Drew", "DSAMPLE@washingtonwaldorf.org"))
        self.assertEqual(ws.appended_rows, [])

        # New email -> appended cleanly to A1:D1 as Pending (mid-month signup)
        self.assertTrue(self.app_mod.ensure_bread_subscription_row(sheet, "New VIP", "newvip@example.com"))
        self.assertEqual(ws.appended_rows, [(["New VIP", "newvip@example.com", "Pending", ""], "A1:D1")])

    def test_pending_vips_excluded_from_brevo_vip_lists_and_monthly_billing(self):
        sheet_vips = [
            {"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Status": "Active", "Last Date Paid": ""},
            {"Name": "Tarina Szemzo", "Email": "tarinaszem@gmail.com", "Status": "Pending", "Last Date Paid": ""},
            {"Name": "Torie Gorges", "Email": "torie.gorges@gmail.com", "Status": "Paused", "Last Date Paid": ""},
        ]
        plan = wa.compute_sync_plan([], sheet_vips, [])
        by_em = {c["email"]: c["listIds"] for c in plan["new_contacts"]}
        self.assertEqual(by_em["dsample@washingtonwaldorf.org"], [2, 3, 4])
        self.assertEqual(by_em["torie.gorges@gmail.com"], [2, 4])
        # Pending mid-month signup ONLY gets Regular List 2 (excluded from List 3 & List 4 monthly dues)
        self.assertEqual(by_em["tarinaszem@gmail.com"], [2])

        # Verify monthly-billing-blast also excludes Pending rows (and requires CRON_SECRET)
        fake_sheet = FakeSheet({"Bread Subscriptions": FakeWorksheet(sheet_vips)})
        with patch.dict(os.environ, {"CRON_SECRET": "test-cron-secret"}), \
             patch.object(self.app_mod, "get_sheet", return_value=fake_sheet):
            resp = self.client.post(
                "/tasks/monthly-billing-blast?dry_run=1",
                headers={"Authorization": "Bearer test-cron-secret"},
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertNotIn("tarinaszem@gmail.com", data["reminded"])
        self.assertIn("dsample@washingtonwaldorf.org", data["reminded"])

    def test_vip_holiday_addon_pricing_portal_and_email(self):
        menu = [
            {
                "Item Name": "Country Bread - Large",
                "Description": "Wheat, Water, Salt",
                "Price": "11",
                "Status": "Active",
                "VIP": "Yes",
                "Remaining": "5",
                "Tasting Notes": "Crisp crust.",
                "Photo": "country-bread.jpg",
            },
            {
                "Item Name": "Multi-grain Sandwich Loaf",
                "Description": "Seeds, Wheat",
                "Price": "15",
                "Status": "Active",
                "VIP": "Yes",
                "Remaining": "5",
                "Tasting Notes": "Nutty crunch.",
                "Photo": "",
            },
            {
                "Item Name": "100% Whole Rye Chocolate Chip Cookies - 6 ct.",
                "Description": "Dark Chocolate, Whole Rye Flour, Butter",
                "Price": "25",
                "Status": "Active",
                "VIP": "Add-on",
                "Remaining": "5",
                "Tasting Notes": "Delicate buttery thin crisp.",
                "Photo": "",
            },
        ]

        # 1. Pricing cases
        p_loaf_only = self.app_mod.calculate_vip_order_pricing("1x Country Bread - Large", menu)
        self.assertEqual(p_loaf_only["total_due"], 0.0)
        self.assertEqual(p_loaf_only["order_total_label"], "VIP Prepaid")
        self.assertEqual(p_loaf_only["payment_status"], "Paid")

        p_combo = self.app_mod.calculate_vip_order_pricing(
            "1x Country Bread - Large, 1x 100% Whole Rye Chocolate Chip Cookies - 6 ct.", menu
        )
        self.assertEqual(p_combo["addon_total"], 25.0)
        self.assertEqual(p_combo["upgrade_fee"], 0.0)
        self.assertEqual(p_combo["total_due"], 25.0)
        self.assertEqual(p_combo["order_total_label"], "VIP + $25.00")
        self.assertEqual(p_combo["payment_status"], "Paid (Pending $25.00)")
        self.assertEqual(p_combo["subscription_summary"], "1x Country Bread - Large")

        p_mg_combo = self.app_mod.calculate_vip_order_pricing(
            "1x Multi-grain Sandwich Loaf, 1x 100% Whole Rye Chocolate Chip Cookies - 6 ct.", menu
        )
        self.assertEqual(p_mg_combo["total_due"], 29.0)
        self.assertEqual(p_mg_combo["order_total_label"], "VIP + $29.00")
        self.assertEqual(p_mg_combo["payment_status"], "Paid (Pending $29.00)")

        p_addon_only = self.app_mod.calculate_vip_order_pricing(
            "1x 100% Whole Rye Chocolate Chip Cookies - 6 ct.", menu
        )
        self.assertFalse(p_addon_only["has_subscription_loaf"])
        self.assertEqual(p_addon_only["total_due"], 25.0)
        self.assertEqual(p_addon_only["order_total_label"], "$25.00")
        self.assertEqual(p_addon_only["payment_status"], "Pending")

        # 2. VIP Portal HTML renders Holiday Specials & Add-ons section
        fake_settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/17/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "Pickup Windows", "Value": "By appointment"},
            {"Setting Name": "DC Pickup Windows", "Value": "Friday 12/18"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 12/18 at Pickup"},
            {"Setting Name": "8001 Woodmont (Front desk delivery)", "Value": "Friday 12/18 at 4:00 PM"},
        ]
        orders_ws = FakeWorksheet([])
        vip_ws = FakeWorksheet([{"Name": "Drew", "Email": "dsample@washingtonwaldorf.org", "Size": "Large"}])
        fake_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
            "Orders": orders_ws,
            "Bread Subscriptions": vip_ws,
        })

        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet):
            vip_page = self.client.get("/vip")
        self.assertEqual(vip_page.status_code, 200)
        vip_body = vip_page.get_data(as_text=True)
        self.assertIn("Holiday Specials &amp; Add-ons", vip_body)
        self.assertIn("100% Whole Rye Chocolate Chip Cookies - 6 ct.", vip_body)
        self.assertIn("$25", vip_body)

        # 3. /vip-submit records ONLY the loaf in Last Loaf and charges full $25 for cookies
        recorded_loaves = []
        sent_vip_emails = []
        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet), \
             patch.object(self.app_mod.vip_auto_order, "record_vip_last_order", side_effect=lambda *a: recorded_loaves.append(a)), \
             patch.object(self.app_mod, "send_vip_email", side_effect=lambda *a, **kw: sent_vip_emails.append((a, kw))):
            post_resp = self.client.post("/vip-submit", data={
                "name": "Drew Sample",
                "contact": "dsample@washingtonwaldorf.org",
                "order_summary": "1x Country Bread - Large, 1x 100% Whole Rye Chocolate Chip Cookies - 6 ct.",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Friday 12/18 at Pickup",
                "notes": "",
            })
        self.assertEqual(post_resp.status_code, 302)
        self.assertEqual(orders_ws.appended_rows[0][8], "VIP + $25.00")
        self.assertEqual(orders_ws.appended_rows[0][9], "Paid (Pending $25.00)")
        self.assertEqual(recorded_loaves[0][2], "1x Country Bread - Large")
        self.assertEqual(sent_vip_emails[0][1]["addon_total"], 25.0)
        self.assertEqual(sent_vip_emails[0][1]["total_due"], 25.0)

        # 4. Weekly VIP email renders Add-on under separate section with full price
        bake_dt = wa.parse_bake_date("12/17/2026")
        deadline_dt = wa.parse_bake_date("12/15/2026")
        email_html = wa.render_vip_email_html(bake_dt, deadline_dt, menu, {"WWS (Pickup) Info": "Friday 12/18"})
        self.assertIn("Holiday Specials &amp; Add-ons (Not Included in Subscription)", email_html)
        self.assertIn("$25.00 Add-on", email_html)

    def test_vip_extra_loaf_billing_and_portal(self):
        menu = [
            {"Item Name": "Country Bread - Large", "Price": "11", "Status": "Active", "VIP": "Yes", "Remaining": "5", "Description": ""},
            {"Item Name": "Farmers Bread", "Price": "12", "Status": "Active", "VIP": "Yes", "Remaining": "5", "Description": ""},
            {"Item Name": "Multi-grain Sandwich Loaf", "Price": "15", "Status": "Active", "VIP": "Yes", "Remaining": "5", "Description": ""},
        ]

        # Drew Sample scenario: 2x Farmers Bread -> 1 included VIP loaf + 1 extra at $12 retail
        p_drew = self.app_mod.calculate_vip_order_pricing("2x Farmers Bread", menu)
        self.assertTrue(p_drew["has_subscription_loaf"])
        self.assertEqual(p_drew["subscription_summary"], "1x Farmers Bread")
        self.assertEqual(p_drew["extra_loaf_total"], 12.0)
        self.assertEqual(p_drew["upgrade_fee"], 0.0)
        self.assertEqual(p_drew["total_due"], 12.0)
        self.assertEqual(p_drew["order_total_label"], "VIP + $12.00")
        self.assertEqual(p_drew["payment_status"], "Paid (Pending $12.00)")

        # Two different loaves: VIP credit applies to higher-value loaf ($12 Farmers), extra is $11 Country
        p_mix = self.app_mod.calculate_vip_order_pricing("1x Country Bread - Large, 1x Farmers Bread", menu)
        self.assertEqual(p_mix["subscription_summary"], "1x Farmers Bread")
        self.assertEqual(p_mix["extra_loaf_total"], 11.0)
        self.assertEqual(p_mix["total_due"], 11.0)
        self.assertEqual(p_mix["payment_status"], "Paid (Pending $11.00)")

        # 2x Multi-grain: 1 VIP loaf (+$4 upgrade) + 1 extra at full $15 retail = $19.00 due
        p_mg2 = self.app_mod.calculate_vip_order_pricing("2x Multi-grain Sandwich Loaf", menu)
        self.assertEqual(p_mg2["upgrade_fee"], 4.0)
        self.assertEqual(p_mg2["extra_loaf_total"], 15.0)
        self.assertEqual(p_mg2["total_due"], 19.0)
        self.assertEqual(p_mg2["payment_status"], "Paid (Pending $19.00)")

        # Verify /vip-submit + /vip-success render the $12.00 extra-loaf balance due
        fake_settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/17/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 12/18 at Pickup"},
        ]
        orders_ws = FakeWorksheet([])
        vip_ws = FakeWorksheet([{"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Size": "Large"}])
        fake_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
            "Orders": orders_ws,
            "Bread Subscriptions": vip_ws,
        })
        sent_emails = []
        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet), \
             patch.object(self.app_mod.vip_auto_order, "record_vip_last_order"), \
             patch.object(self.app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: sent_emails.append((subj, rcpt, body))):
            resp = self.client.post("/vip-submit", data={
                "name": "Drew Sample",
                "contact": "dsample@washingtonwaldorf.org",
                "order_summary": "2x Farmers Bread",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Friday 12/18 at Pickup",
                "notes": "",
            }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(orders_ws.appended_rows[0][8], "VIP + $12.00")
        self.assertEqual(orders_ws.appended_rows[0][9], "Paid (Pending $12.00)")
        page_html = resp.get_data(as_text=True)
        self.assertIn("Payment Due Now: $12.00", page_html)
        self.assertIn("Additional loaf(s)", page_html)
        self.assertIn("Payment Due Now: $12.00", sent_emails[0][2])

    def test_gift_certificate_checkout_and_lookup_flow(self):
        menu = [
            {"Item Name": "Country Bread - Large", "Price": "11", "Status": "Active", "VIP": "Yes", "Remaining": "10", "Description": ""},
            {"Item Name": "Multi-grain Sandwich Loaf", "Price": "15", "Status": "Active", "VIP": "Yes", "Remaining": "10", "Description": ""},
        ]
        fake_settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/24/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Friday 12/25 at Pickup"},
        ]
        gc_rows = [
            {
                "Serial ID": "AB-001",
                "Issue Date": "12/18/2026",
                "Purchaser Name": "Sarah Chen",
                "Purchaser Contact": "sarah@example.com",
                "Recipient Name": "Linda Chen",
                "Purchase Payment": "Paid (Venmo)",
                "Initial Value": 50.0,
                "Total Redeemed": 0.0,
                "Remaining Balance": 50.0,
                "Manual Override": "",
                "Status": "Active",
                "Last Used Date": "",
            },
            {
                "Serial ID": "AB-002",
                "Issue Date": "12/18/2026",
                "Purchaser Name": "Marcus Lee",
                "Purchaser Contact": "marcus@example.com",
                "Recipient Name": "",
                "Purchase Payment": "Paid (Cash)",
                "Initial Value": 25.0,
                "Total Redeemed": 14.0,
                "Remaining Balance": 11.0,
                "Manual Override": "",
                "Status": "Partially Redeemed",
                "Last Used Date": "12/10/2026",
            },
        ]

        # 1. Full redemption: AB-001 ($50, Recipient blank!) on $11 loaf -> auto-registers recipient on first use
        gc_rows[0]["Recipient Name"] = ""
        gc_ws = FakeWorksheet(gc_rows, col1=["Serial ID", "AB-001", "AB-002"])
        orders_ws = FakeWorksheet([])
        gc_log_ws = FakeWorksheet([])
        fake_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
            "Orders": orders_ws,
            "Gift Cards": gc_ws,
            "Gift Card Log": gc_log_ws,
        })
        emails_full = []
        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet), \
             patch.object(self.app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: emails_full.append(body)):
            resp = self.client.post("/submit", data={
                "name": "Linda Chen",
                "contact": "linda@example.com",
                "order_summary": "1x Country Bread - Large",
                "order_total": "11.00",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Friday 12/25 at Pickup",
                "gift_card_code": "ab-1",
                "notes": "",
            }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(orders_ws.appended_rows[0][8], "$11.00")
        self.assertEqual(orders_ws.appended_rows[0][9], "Paid (GC AB-001)")
        self.assertEqual(orders_ws.appended_rows[0][10], "Gift Certificate")
        self.assertEqual(orders_ws.appended_rows[0][11], "AB-001 (-$11.00)")
        self.assertEqual(len(gc_log_ws.appended_rows), 1)
        self.assertEqual(gc_log_ws.appended_rows[0][1], "AB-001")
        self.assertEqual(gc_log_ws.appended_rows[0][5], 11.0)
        self.assertEqual(gc_log_ws.appended_rows[0][10], 39.0)
        # Verify blank Recipient Name (row 2, col 5) was auto-registered on first use!
        self.assertIn((2, 5, "Linda Chen"), gc_ws.updated_cells)
        body = resp.get_data(as_text=True)
        self.assertIn("Paid in Full with Gift Certificate", body)
        self.assertIn("$39.00", body)
        self.assertNotIn("Step 2: Complete Your Payment", body)
        self.assertIn("Paid in Full with Gift Certificate", emails_full[0])

        # 2. Split payment: AB-002 ($11 remaining) on $15 loaf -> GC AB-002 -$11.00 (Pending $4.00)
        orders_ws2 = FakeWorksheet([])
        gc_log_ws2 = FakeWorksheet([])
        fake_sheet2 = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
            "Orders": orders_ws2,
            "Gift Cards": FakeWorksheet(gc_rows),
            "Gift Card Log": gc_log_ws2,
        })
        emails_split = []
        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet2), \
             patch.object(self.app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: emails_split.append(body)):
            resp2 = self.client.post("/submit", data={
                "name": "Marcus Lee",
                "contact": "marcus@example.com",
                "order_summary": "1x Multi-grain Sandwich Loaf",
                "order_total": "15.00",
                "logistics": "WWS (Pickup)",
                "wws_pickup_window": "Friday 12/25 at Pickup",
                "gift_card_code": "AB-002",
                "notes": "",
            }, follow_redirects=True)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(orders_ws2.appended_rows[0][9], "GC AB-002 -$11.00 (Pending $4.00)")
        self.assertEqual(orders_ws2.appended_rows[0][10], "Gift Certificate + Venmo/Zelle")
        body2 = resp2.get_data(as_text=True)
        self.assertIn("Pay $4.00 @aiarabakery", body2)
        self.assertIn("Pay $4.00 with Venmo", emails_split[0])

        # 3. /gift-card balance lookup with Cloudflare Turnstile (NO name/email required, zero PII leaked)
        self.app_mod.app.testing = True
        with patch.dict(os.environ, {"TURNSTILE_SITE_KEY": "test-site", "TURNSTILE_SECRET_KEY": "test-secret"}), \
             patch.object(self.app_mod, "get_sheet", return_value=fake_sheet), \
             patch.object(self.app_mod, "verify_turnstile_token", side_effect=lambda tok, remote_ip="": tok == "valid-tok"):
            ok_lookup = self.client.post("/gift-card", data={"serial": "ab-1", "cf-turnstile-response": "valid-tok"})
            bot_lookup = self.client.post("/gift-card", data={"serial": "AB-001", "cf-turnstile-response": "bad-tok"})
        self.assertEqual(ok_lookup.status_code, 200)
        ok_html = ok_lookup.get_data(as_text=True)
        self.assertIn("AB-001", ok_html)
        self.assertIn("$50.00", ok_html)
        self.assertNotIn("sarah@example.com", ok_html)
        self.assertIn("human verification", bot_lookup.get_data(as_text=True).lower())

        # 4. /gift-card/purchase creates suffixed AB-011-XXXX & AB-012-XXXX pending rows without needing recipient name
        gc_purchase_ws = FakeWorksheet([], col1=["Serial ID"] + [f"AB-{i:03d}" for i in range(1, 11)])
        purchase_sheet = FakeSheet({"Gift Cards": gc_purchase_ws})
        purchase_emails = []
        with patch.dict(os.environ, {"TURNSTILE_SITE_KEY": "test-site", "TURNSTILE_SECRET_KEY": "test-secret"}), \
             patch.object(self.app_mod, "get_sheet", return_value=purchase_sheet), \
             patch.object(self.app_mod, "verify_turnstile_token", return_value=True), \
             patch.object(self.app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: purchase_emails.append((subj, rcpt, body))):
            buy_resp = self.client.post("/gift-card/purchase", data={
                "amount": "25",
                "quantity": "2",
                "purchaser_name": "Hannah Park",
                "purchaser_email": "hannah@example.com",
                "recipient_name": "",
                "delivery_method": "Pickup at WWS",
                "notes": "Holiday gifts",
                "cf-turnstile-response": "valid-tok",
            })
        self.assertEqual(buy_resp.status_code, 200)
        buy_html = buy_resp.get_data(as_text=True)
        self.assertIn("Gift Certificate Reserved!", buy_html)
        self.assertIn("$50.00", buy_html)
        # Verify row 12 (AB-011-XXXX) and row 13 (AB-012-XXXX) written to col 1 as Pending Payment
        col1_vals = [val for (r, c, val) in gc_purchase_ws.updated_cells if c == 1]
        self.assertEqual(len(col1_vals), 2)
        self.assertRegex(col1_vals[0], r"^AB-011-[A-HJ-NP-Z2-9]{4}$")
        self.assertRegex(col1_vals[1], r"^AB-012-[A-HJ-NP-Z2-9]{4}$")
        self.assertIn(col1_vals[0], purchase_emails[0][2])
        self.assertIn("$50.00", purchase_emails[0][2])

    def test_temporary_12_23_delivery_option_and_expiration(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        ny = ZoneInfo("America/New_York")
        delivery_opt = self.app_mod.SPECIAL_DELIVERY_OPTION

        # 1. Availability window: active through Mon 12/21/2026 11:59 PM ET, hidden starting Tue 12/22/2026 12:00 AM ET
        self.assertTrue(self.app_mod.is_special_delivery_available(datetime(2026, 12, 18, 18, 0, tzinfo=ny)))
        self.assertTrue(self.app_mod.is_special_delivery_available(datetime(2026, 12, 21, 23, 59, 59, tzinfo=ny)))
        self.assertFalse(self.app_mod.is_special_delivery_available(datetime(2026, 12, 22, 0, 0, 0, tzinfo=ny)))

        menu = [
            {"Item Name": "Country Bread - Large", "Price": "11", "Status": "Active", "VIP": "Yes", "Remaining": "10", "Description": ""},
            {"Item Name": "Multi-grain Sandwich Loaf", "Price": "15", "Status": "Active", "VIP": "Yes", "Remaining": "10", "Description": ""},
        ]
        fake_settings = [
            {"Setting Name": "Next Bake Date", "Value": "12/22/2026"},
            {"Setting Name": "Store Status", "Value": "Open"},
            {"Setting Name": "WWS (Pickup) Info", "Value": "Wednesday 12/23 at 3:00PM"},
        ]
        base_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
        })

        # 2. Dropdown renders option + 10-mile note while active (with +$5 on regular, no +$5 on VIP), and hides both after expiration
        vip_delivery_opt = self.app_mod.format_vip_delivery_label(delivery_opt)
        self.assertEqual(vip_delivery_opt, "Delivery - Wednesday 12/23")
        with patch.object(self.app_mod, "get_sheet", return_value=base_sheet), \
             patch.object(self.app_mod, "is_special_delivery_available", return_value=True):
            home_active = self.client.get("/").get_data(as_text=True)
            vip_active = self.client.get("/vip").get_data(as_text=True)
        self.assertIn(delivery_opt, home_active)
        self.assertIn("10 miles of Washington Waldorf School or Clarksburg, MD", home_active)
        self.assertIn('name="delivery_address"', home_active)
        self.assertIn(vip_delivery_opt, vip_active)
        self.assertNotIn("(+$5)", vip_active)
        self.assertIn("included free for VIP subscribers", vip_active)
        self.assertIn('name="delivery_address"', vip_active)

        with patch.object(self.app_mod, "get_sheet", return_value=base_sheet), \
             patch.object(self.app_mod, "is_special_delivery_available", return_value=False):
            home_expired = self.client.get("/").get_data(as_text=True)
            vip_expired = self.client.get("/vip").get_data(as_text=True)
        for html_body in (home_expired, vip_expired):
            self.assertNotIn(delivery_opt, html_body)
            self.assertNotIn(vip_delivery_opt, html_body)
            self.assertNotIn('name="delivery_address"', html_body)

        # 3. Regular checkout with 12/23 delivery: adds $5 server-side (even if client total tampered), stores address, renders receipt & email
        orders_ws = FakeWorksheet([])
        reg_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
            "Orders": orders_ws,
        })
        reg_emails = []
        with patch.object(self.app_mod, "get_sheet", return_value=reg_sheet), \
             patch.object(self.app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: reg_emails.append(body)):
            # Missing address rejected with 400
            bad_resp = self.client.post("/submit", data={
                "name": "Alex Rivera",
                "contact": "alex@example.com",
                "order_summary": "1x Country Bread - Large",
                "order_total": "16.00",
                "logistics": delivery_opt,
                "delivery_address": "   ",
            })
            self.assertEqual(bad_resp.status_code, 400)
            self.assertEqual(len(orders_ws.appended_rows), 0)

            # Valid delivery order: $11 loaf + $5 delivery = $16.00
            ok_resp = self.client.post("/submit", data={
                "name": "Alex Rivera",
                "contact": "alex@example.com",
                "order_summary": "1x Country Bread - Large",
                "order_total": "11.00",  # intentionally tampered; server must enforce $16.00
                "logistics": delivery_opt,
                "delivery_address": "123 Maple Ln, Clarksburg, MD 20871",
                "notes": "Leave on porch",
            }, follow_redirects=True)
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(orders_ws.appended_rows[0][3], "1x Country Bread - Large")
        self.assertEqual(orders_ws.appended_rows[0][4], delivery_opt)
        self.assertEqual(orders_ws.appended_rows[0][5], "123 Maple Ln, Clarksburg, MD 20871")
        self.assertEqual(orders_ws.appended_rows[0][8], "$16.00")
        self.assertEqual(orders_ws.appended_rows[0][9], "Pending")
        ok_html = ok_resp.get_data(as_text=True)
        self.assertIn("Delivery Fee", ok_html)
        self.assertIn("+$5.00", ok_html)
        self.assertIn("$16.00", ok_html)
        self.assertIn("Delivery Address:", ok_html)
        self.assertIn("123 Maple Ln, Clarksburg, MD 20871", ok_html)
        self.assertIn("Delivery Fee", reg_emails[0])
        self.assertIn("Delivery Address:", reg_emails[0])
        self.assertIn("123 Maple Ln, Clarksburg, MD 20871", reg_emails[0])

        # 4. VIP checkout with delivery: complimentary ($0 delivery fee), still captures address & preserves standing Last Delivery
        vip_orders_ws = FakeWorksheet([])
        vip_subs_ws = FakeWorksheet([{"Name": "Drew Sample", "Email": "dsample@washingtonwaldorf.org", "Size": "Large"}])
        vip_sheet = FakeSheet({
            "Menu": FakeWorksheet(menu),
            "Settings": FakeWorksheet(fake_settings),
            "Orders": vip_orders_ws,
            "Bread Subscriptions": vip_subs_ws,
        })
        recorded_last = []
        vip_emails = []
        with patch.object(self.app_mod, "get_sheet", return_value=vip_sheet), \
             patch.object(self.app_mod.vip_auto_order, "record_vip_last_order", side_effect=lambda s, e, l, d: recorded_last.append((e, l, d))), \
             patch.object(self.app_mod, "call_brevo_api", side_effect=lambda subj, rcpt, body: vip_emails.append(body)):
            vip_resp = self.client.post("/vip-submit", data={
                "name": "Drew Sample",
                "contact": "dsample@washingtonwaldorf.org",
                "order_summary": "1x Country Bread - Large",
                "logistics": vip_delivery_opt,
                "delivery_address": "4800 Sangamore Rd, Bethesda, MD 20816",
                "notes": "",
            }, follow_redirects=True)
            vip_mg_resp = self.client.post("/vip-submit", data={
                "name": "Drew Sample",
                "contact": "dsample@washingtonwaldorf.org",
                "order_summary": "1x Multi-grain Sandwich Loaf",
                "logistics": vip_delivery_opt,
                "delivery_address": "4800 Sangamore Rd, Bethesda, MD 20816",
                "notes": "",
            }, follow_redirects=True)
        self.assertEqual(vip_resp.status_code, 200)
        self.assertEqual(vip_orders_ws.appended_rows[0][4], vip_delivery_opt)
        self.assertEqual(vip_orders_ws.appended_rows[0][5], "4800 Sangamore Rd, Bethesda, MD 20816")
        self.assertEqual(vip_orders_ws.appended_rows[0][8], "VIP Prepaid")
        self.assertEqual(vip_orders_ws.appended_rows[0][9], "Paid")
        # Standing Last Delivery must NOT be overwritten with one-off delivery
        self.assertEqual(recorded_last[0], ("dsample@washingtonwaldorf.org", "1x Country Bread - Large", ""))
        vip_html = vip_resp.get_data(as_text=True)
        self.assertIn("VIP Prepaid", vip_html)
        self.assertNotIn("Delivery Fee", vip_html)
        self.assertIn("4800 Sangamore Rd, Bethesda, MD 20816", vip_html)
        self.assertIn("deliver your order to the address listed above", vip_html)
        self.assertIn("VIP Prepaid", vip_emails[0])
        self.assertIn("Delivery Address:", vip_emails[0])

        # Multi-grain VIP + Free Delivery = $4.00 upgrade only (no +$5 delivery fee)
        self.assertEqual(vip_mg_resp.status_code, 200)
        self.assertEqual(vip_orders_ws.appended_rows[1][8], "VIP + $4.00")
        self.assertEqual(vip_orders_ws.appended_rows[1][9], "Paid (Pending $4)")

        # 5. Settings-driven reuse: dormant after expiry, instant kill switch, future snow-day reuse, and full-time mode
        future_dt = datetime(2027, 2, 16, 12, 0, tzinfo=ny)
        # Dormant after 12/21/2026
        self.assertFalse(self.app_mod.is_special_delivery_available(
            future_dt,
            settings={"Delivery Enabled": "Yes", "Delivery Expires": "12/21/2026"},
        ))
        # Instant kill switch overrides active expiry
        self.assertFalse(self.app_mod.is_special_delivery_available(
            datetime(2026, 12, 19, 12, 0, tzinfo=ny),
            settings={"Delivery Enabled": "No", "Delivery Expires": "12/21/2026"},
        ))
        # Re-enabled for a future school closure with custom label & fee
        reused_settings = {
            "Delivery Enabled": "Yes",
            "Delivery Expires": "02/17/2027",
            "Delivery Option Label": "Delivery - Friday 2/19 (+$6)",
            "Delivery Fee": "$6.00",
            "Delivery Note": "Snow day delivery within 10 miles.",
        }
        reused_cfg = self.app_mod.get_delivery_config(settings=reused_settings, now_ny=future_dt)
        self.assertTrue(reused_cfg["available"])
        self.assertEqual(reused_cfg["option_label"], "Delivery - Friday 2/19 (+$6)")
        self.assertEqual(reused_cfg["fee"], 6.0)
        self.assertEqual(self.app_mod.get_delivery_fee("Delivery - Friday 2/19 (+$6)", reused_settings), 6.0)
        # Full-time permanent delivery (Enabled=Yes, Delivery Expires blank or 'Always')
        self.assertTrue(self.app_mod.is_special_delivery_available(
            datetime(2028, 6, 1, 12, 0, tzinfo=ny),
            settings={"Delivery Enabled": "Yes", "Delivery Expires": "", "Delivery Option Label": "Local Delivery (+$5)"},
        ))
        self.assertTrue(self.app_mod.is_special_delivery_available(
            datetime(2028, 6, 1, 12, 0, tzinfo=ny),
            settings={"Delivery Enabled": "Yes", "Delivery Expires": "Always"},
        ))


if __name__ == "__main__":
    unittest.main()


