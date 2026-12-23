import os
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "api"))

import bakery_config as bakery_cfg  # noqa: E402
import emails as emails_mod  # noqa: E402
import gift_cards as gc_mod  # noqa: E402
import index as app_mod  # noqa: E402
import pricing as pricing_mod  # noqa: E402


def _make_fake_sheet(store_status="Open", next_bake="05/20/2099"):
    settings_rows = [
        {"Setting Name": "Store Status", "Value": store_status},
        {"Setting Name": "Next Bake Date", "Value": next_bake},
        {"Setting Name": "Clarksburg Pickup Window", "Value": "Sat 10:00 AM - 12:00 PM"},
        {"Setting Name": "WWS Pickup Window", "Value": "Fri 3:30 PM - 5:00 PM"},
        {"Setting Name": "DC Pickup Window", "Value": "Sat 9:00 AM - 10:30 AM"},
        {"Setting Name": "8001 Woodmont Delivery", "Value": "Fri 2:00 PM"},
    ]
    menu_rows = [
        {
            "Item Name": "Country Loaf",
            "Price": "12",
            "Remaining": "8",
            "Status": "Active",
            "VIP": "Yes",
            "Description": "Flour, water, salt",
        },
        {
            "Item Name": "Holiday Cookie Box",
            "Price": "18",
            "Remaining": "5",
            "Status": "Active",
            "VIP": "Add-on",
            "Description": "Butter, sugar, flour",
        },
    ]

    settings_ws = MagicMock()
    settings_ws.get_all_records.return_value = settings_rows

    menu_ws = MagicMock()
    menu_ws.get_all_records.return_value = menu_rows

    subs_ws = MagicMock()
    subs_ws.col_values.return_value = ["Email/Phone"]

    sheet = MagicMock()

    def _worksheet(name):
        if name == "Settings":
            return settings_ws
        if name == "Menu":
            return menu_ws
        if name == "Subscribers":
            return subs_ws
        return MagicMock()

    sheet.worksheet.side_effect = _worksheet
    return sheet


class Phase4ModularBackendAndTemplatesTests(unittest.TestCase):
    def setUp(self):
        app_mod.app.testing = True
        app_mod._reset_sheet_cache()
        self.client = app_mod.app.test_client()

    def test_extracted_modules_reexported_on_index(self):
        self.assertIs(app_mod.calculate_vip_order_pricing, pricing_mod.calculate_vip_order_pricing)
        self.assertIs(app_mod.calculate_regular_order_total, pricing_mod.calculate_regular_order_total)
        self.assertIs(app_mod.enrich_menu_items, pricing_mod.enrich_menu_items)
        self.assertIs(app_mod.apply_gift_card_to_order, gc_mod.apply_gift_card_to_order)
        self.assertIs(app_mod.lookup_gift_card, gc_mod.lookup_gift_card)
        self.assertIs(app_mod.build_receipt_rows_html, emails_mod.build_receipt_rows_html)
        self.assertIs(app_mod.build_pickup_details_html, emails_mod.build_pickup_details_html)

    def test_emails_module_shared_wrapper_and_builders(self):
        subj, html = emails_mod.build_bakery_email(
            recipient="alice@example.com",
            name="Alice",
            total="12.00",
            is_late=False,
            order_summary="1x Country Loaf",
            logistics="Clarksburg Pickup",
            logistics_details="Sat 10:00 AM - 12:00 PM",
            deadline_text="Wednesday, May 18 at 8:00 PM",
        )
        self.assertIn("Order Received", subj)
        self.assertIn("Aiara Bakery", html)
        self.assertIn(bakery_cfg.ZELLE_EMAIL, html)
        self.assertIn("Country Loaf", html)
        self.assertIn("&times;1", html)

        vip_html = emails_mod.build_vip_email_html(
            name="Bob",
            order_summary="1x Country Loaf",
            logistics="Clarksburg Pickup",
            logistics_details="Sat 10:00 AM - 12:00 PM",
        )
        self.assertIn("VIP Prepaid", vip_html)
        self.assertIn("covered by your monthly VIP subscription", vip_html)

        gc_html = emails_mod.build_gift_card_purchase_email_html(
            purchaser_name="Cara",
            serials=["AB-012-7K4M"],
            amount_each=25.0,
            quantity=1,
            total_due=25.0,
        )
        self.assertIn("AB-012-7K4M", gc_html)
        self.assertIn(bakery_cfg.ZELLE_EMAIL, gc_html)

    def test_static_assets_served(self):
        with self.client.get("/static/bakery.css") as css_resp:
            self.assertEqual(css_resp.status_code, 200)
            css_text = css_resp.get_data(as_text=True)
            self.assertIn("--primary-brown", css_text)
            self.assertIn(".lightbox", css_text)

        with self.client.get("/static/bakery.js") as js_resp:
            self.assertEqual(js_resp.status_code, 200)
            js_text = js_resp.get_data(as_text=True)
            self.assertIn("setupPhotoLightbox", js_text)
            self.assertIn("togglePickupAreas", js_text)
            self.assertIn("initSubmitReset", js_text)

    def test_all_templates_extend_base_with_standardized_fonts_and_no_playfair(self):
        fake_sheet = _make_fake_sheet(store_status="Open")

        with patch.object(app_mod, "get_sheet", return_value=fake_sheet), \
             patch.object(app_mod.weekly_automation, "upsert_brevo_subscriber"):
            responses = [
                ("/", self.client.get("/"), 200),
                ("/early-access", self.client.get("/early-access"), 200),
                ("/vip", self.client.get("/vip"), 200),
                ("/success", self.client.get("/success?name=Alice&total=12.00&order_summary=1x+Country+Loaf&logistics=Clarksburg+Pickup&logistics_details=Sat+10AM&deadline_text=Tue+8PM"), 200),
                ("/vip-success", self.client.get("/vip-success?name=Bob&order_summary=1x+Country+Loaf&logistics=Clarksburg+Pickup&logistics_details=Sat+10AM"), 200),
                ("/join", self.client.get("/join"), 200),
                ("/subscribe", self.client.post("/subscribe", data={"email": "new@example.com"}), 200),
                ("/unsubscribe", self.client.get("/unsubscribe?email=new@example.com"), 200),
                ("/gift-card", self.client.get("/gift-card"), 200),
                ("/submit (error.html)", self.client.post("/submit", data={"name": "", "contact": "bad"}), 400),
            ]

        for label, resp, expected_status in responses:
            with self.subTest(route=label):
                self.assertEqual(resp.status_code, expected_status)
                html = resp.get_data(as_text=True)
                self.assertIn("/static/bakery.css", html)
                self.assertIn("Roboto+Slab", html)
                self.assertNotIn("Playfair Display", html)
                self.assertNotIn("Playfair+Display", html)

    def test_storefront_and_vip_disable_hidden_selects_and_wire_shared_js(self):
        fake_sheet = _make_fake_sheet(store_status="Open")

        with patch.object(app_mod, "get_sheet", return_value=fake_sheet):
            home_html = self.client.get("/").get_data(as_text=True)
            vip_html = self.client.get("/vip").get_data(as_text=True)

        for label, html, btn_label in [
            ("home", home_html, "Submit Order"),
            ("vip", vip_html, "Lock in my Order"),
        ]:
            with self.subTest(page=label):
                self.assertIn('<script src="/static/bakery.js"></script>', html)
                self.assertIn(f"window.AiaraBakery.initSubmitReset('submitBtn', '{btn_label}')", html)
                self.assertIn("window.AiaraBakery.togglePickupAreas(", html)
                for loc in bakery_cfg.PICKUP_LOCATIONS:
                    self.assertIn(f'<select name="{loc["field_name"]}" disabled>', html)

    def test_success_page_uses_static_bread_pile_image(self):
        resp = self.client.get(
            "/success?name=Alice&total=12.00&order_summary=1x+Country+Loaf&logistics=Clarksburg+Pickup&deadline_text=Tue+8PM"
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("/static/images/bread-pile.jpg", html)
        self.assertNotIn("/Bread_Pile.jpg", html)


if __name__ == "__main__":
    unittest.main()
