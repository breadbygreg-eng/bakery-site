import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "api"))

import index as app_mod  # noqa: E402


class Phase5PolishTests(unittest.TestCase):
    def setUp(self):
        app_mod.app.testing = True
        self.client = app_mod.app.test_client()

    def test_case_insensitive_vip_redirects(self):
        for variant in ("/VIP", "/Vip", "/vIp", "/VIP/", "/vip/"):
            with self.subTest(path=variant):
                resp = self.client.get(variant)
                self.assertEqual(resp.status_code, 301)
                self.assertTrue(resp.headers["Location"].endswith("/vip"))

    def test_vercel_json_valid_with_static_cache_headers(self):
        with open(os.path.join(ROOT, "vercel.json"), "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg.get("version"), 2)
        static_headers = [h for h in cfg.get("headers", []) if h.get("source") == "/static/(.*)"]
        self.assertEqual(len(static_headers), 1)
        cache_vals = [h["value"] for h in static_headers[0].get("headers", []) if h.get("key") == "Cache-Control"]
        self.assertTrue(cache_vals and "max-age=86400" in cache_vals[0])

    def test_requirements_pinned_and_lf_line_endings(self):
        req_path = os.path.join(ROOT, "requirements.txt")
        with open(req_path, "rb") as fh:
            raw = fh.read()
        self.assertNotIn(b"\r\n", raw)
        lines = [ln.strip() for ln in raw.decode("utf-8").splitlines() if ln.strip()]
        self.assertIn("flask>=3.0,<4", lines)
        self.assertIn("gspread>=6.0,<7", lines)
        self.assertIn("google-auth>=2.0,<3", lines)

    def test_unused_bloated_public_png_removed_and_web_jpg_present(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "public", "chocolate-cherry.png")))
        self.assertFalse(os.path.exists(os.path.join(ROOT, "public", "keep.txt")))
        self.assertTrue(os.path.exists(os.path.join(ROOT, "static", "images", "chocolate-cherry.jpg")))


if __name__ == "__main__":
    unittest.main()
