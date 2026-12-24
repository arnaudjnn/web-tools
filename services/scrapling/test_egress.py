"""egress.py: PROXY_URL with or without placeholders."""
import unittest

import egress


class EgressTests(unittest.TestCase):
    def test_a_plain_url_is_used_as_it_is(self):
        self.assertEqual(egress.fill("http://u:p@proxy.test:1"), "http://u:p@proxy.test:1")
        self.assertEqual(egress.parse("http://proxy.test:3128"), {"server": "http://proxy.test:3128"})

    def test_placeholders_are_filled(self):
        p = egress.parse("http://u:pw_country-{country:us}_session-{session}@proxy.test:1")
        self.assertRegex(p["password"], r"^pw_country-US_session-[a-f0-9]{10}$")

    def test_what_is_not_a_proxy_url_is_none(self):
        for bad in ("", None, "proxy.test:1"):
            self.assertIsNone(egress.parse(bad))


if __name__ == "__main__":
    unittest.main()
