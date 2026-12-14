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

    def append_row(self, values, value_input_option="USER_ENTERED"):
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

        # Verify monthly-billing-blast also excludes Pending rows
        fake_sheet = FakeSheet({"Bread Subscriptions": FakeWorksheet(sheet_vips)})
        with patch.object(self.app_mod, "get_sheet", return_value=fake_sheet):
            resp = self.client.post("/tasks/monthly-billing-blast?dry_run=1")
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


if __name__ == "__main__":
    unittest.main()

