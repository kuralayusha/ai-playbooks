"""Size ceiling for the front end (<= 300 KB, DESIGN.md 26.2) and the vendored files match NOTICE."""
import hashlib
import os
import re
import unittest

PANEL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(PANEL, "web")
LIMIT = 300 * 1024


def files():
    for base, _, names in os.walk(WEB):
        for n in names:
            yield os.path.join(base, n)


class BudgetTests(unittest.TestCase):
    def test_front_end_is_under_300_kb(self):
        total = sum(os.path.getsize(p) for p in files())
        self.assertLessEqual(total, LIMIT, f"front end is {total} bytes")

    def test_first_load_is_well_under_the_limit(self):
        """What the browser fetches for the first screen: shell, styles, the vendored libraries and the script modules."""
        first = ["index.html", "css/tokens.css", "css/app.css", "sprite.svg", "vendor/preact.js", "vendor/hooks.js", "vendor/htm.js"]
        total = sum(os.path.getsize(os.path.join(WEB, f)) for f in first)
        for p in files():
            if p.endswith(".js") and os.sep + "js" + os.sep in p:
                total += os.path.getsize(p)
        self.assertLessEqual(total, LIMIT)
        self.assertLessEqual(total, 200 * 1024, "keep the first load comfortably small")  # was 150 KB before stages 3 and 4 (controls, health, usage)

    def test_vendored_files_match_the_notice(self):
        notice = open(os.path.join(PANEL, "NOTICE"), encoding="utf-8").read()
        for name, rel in (("preact.js", "vendor/preact.js"), ("hooks.js", "vendor/hooks.js"), ("htm.js", "vendor/htm.js"), ("sprite.svg", "sprite.svg")):
            want = re.search(rf"^\s*{re.escape(name)}\s+([0-9a-f]{{64}})$", notice, re.M)
            self.assertIsNotNone(want, name)
            got = hashlib.sha256(open(os.path.join(WEB, rel), "rb").read()).hexdigest()
            self.assertEqual(got, want.group(1), f"{rel} changed without a matching NOTICE entry")

    def test_sprite_is_well_formed_xml_with_flat_symbols(self):
        import xml.dom.minidom
        doc = xml.dom.minidom.parse(os.path.join(WEB, "sprite.svg"))
        self.assertEqual(len(doc.getElementsByTagName("svg")), 1, "symbols must not nest svg elements")
        self.assertGreater(len(doc.getElementsByTagName("symbol")), 20)

    def test_notice_carries_the_licenses(self):
        notice = open(os.path.join(PANEL, "NOTICE"), encoding="utf-8").read()
        for needle in ("MIT License", "Apache License", "ISC License", "Version 2.0, January 2004", "Lucide", "preact", "htm"):
            self.assertIn(needle, notice)

    def test_no_external_requests_in_the_front_end(self):
        for p in files():
            if p.endswith((".js", ".css", ".html", ".svg")):
                text = open(p, encoding="utf-8").read()
                if p.endswith("NOTICE"):
                    continue
                for url in re.findall(r"https?://[^\s\"')]+", text):
                    self.assertTrue(url.startswith(("http://www.w3.org/", "http://127.0.0.1")), f"{p}: {url}")


if __name__ == "__main__":
    unittest.main()
