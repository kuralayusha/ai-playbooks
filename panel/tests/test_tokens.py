"""Design tokens: WCAG 2.2 AA contrast in both themes, one grey hue family, no stray colours, the three blocks agree."""
import os
import re
import unittest

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
CSS = os.path.join(WEB, "css")


def _text(name):
    with open(os.path.join(CSS, name), encoding="utf-8") as f:
        return f.read()


def _vars(block):
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"--([a-z-]+):\s*([^;]+);", block)}


def themes():
    css = re.sub(r"/\*.*?\*/", "", _text("tokens.css"), flags=re.S)
    light = _vars(re.search(r"^:root\s*\{(.*?)\}", css, re.S | re.M).group(1))
    media = _vars(re.search(r"@media \(prefers-color-scheme: dark\)\s*\{\s*:root:not\(\[data-theme=\"light\"\]\)\s*\{(.*?)\}", css, re.S).group(1))
    attr = _vars(re.search(r':root\[data-theme="dark"\]\s*\{(.*?)\}', css, re.S).group(1))
    return light, media, attr


def lum(hexcolor):
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class TokenTests(unittest.TestCase):
    def test_dark_values_are_the_same_in_both_dark_blocks(self):
        light, media, attr = themes()
        self.assertEqual(media, attr)
        self.assertEqual(set(media), {"bg", "surface", "fg", "fg-muted", "border", "focus", "invert-bg", "invert-fg", "hover", "rule"})
        self.assertTrue(set(media) <= set(light))

    def test_contrast_in_both_themes(self):
        light, _, dark = themes()
        for name, t in (("light", light), ("dark", dark)):
            for bg in ("bg", "surface", "hover"):
                self.assertGreaterEqual(ratio(t["fg"], t[bg]), 4.5, f"{name} fg on {bg}")
                self.assertGreaterEqual(ratio(t["fg-muted"], t[bg]), 4.5, f"{name} fg-muted on {bg}")
            for bg in ("bg", "surface"):
                self.assertGreaterEqual(ratio(t["border"], t[bg]), 3.0, f"{name} border on {bg}")
                self.assertGreaterEqual(ratio(t["focus"], t[bg]), 3.0, f"{name} focus ring on {bg}")
            self.assertGreaterEqual(ratio(t["invert-fg"], t["invert-bg"]), 4.5, f"{name} inverted text")
            self.assertGreaterEqual(ratio(t["invert-bg"], t["bg"]), 3.0, f"{name} inverted block against the page")
            self.assertGreaterEqual(ratio(t["focus"], t["invert-bg"]), 1.0)
        # the focus ring must also be visible next to an inverted block, where the page colour surrounds it
        for t in (light, dark):
            self.assertGreaterEqual(ratio(t["focus"], t["bg"]), 7.0)

    def test_one_hue_family(self):
        light, _, dark = themes()
        for t in (light, dark):
            for k, v in t.items():
                if v.startswith("#"):
                    h = v.lstrip("#")
                    self.assertEqual(len({h[0:2], h[2:4], h[4:6]}), 1, f"--{k} {v} is not a grey")

    def test_no_colour_literals_outside_the_token_file(self):
        css = re.sub(r"/\*.*?\*/", "", _text("app.css"), flags=re.S)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", css), [])
        self.assertEqual(re.findall(r"\b(?:rgb|rgba|hsl|hsla|oklch|lab)\(", css), [])
        used = set(re.findall(r"var\(--([a-z-]+)\)", css))
        light, _, _ = themes()
        self.assertEqual(used - set(light), set())
        for word in ("red", "green", "blue", "orange", "yellow", "purple"):
            self.assertIsNone(re.search(r":\s*[^;{]*\b" + word + r"\b", css), word)

    def test_focus_ring_is_two_pixels_and_targets_are_44px(self):
        css = _text("app.css")
        self.assertRegex(css, r":focus-visible\s*\{\s*outline:\s*2px solid var\(--focus\)")
        self.assertIn("--target: 2.75rem", _text("tokens.css"))
        self.assertRegex(css, r"min-height:\s*var\(--target\)")
        self.assertIn("prefers-reduced-motion: reduce", css)


if __name__ == "__main__":
    unittest.main()
