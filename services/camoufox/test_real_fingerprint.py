"""Draws every OS and screen the forms use with the real Camoufox package (no browser).

Runs in the image (forms.yml): the unit tests stub camoufox, and which sizes can be drawn
depends on the installed fingerprint data.
"""
import unittest

from camoufox.fingerprints import generate_fingerprint

import fingerprint


class RealDrawTests(unittest.TestCase):
    def test_every_pair_can_be_generated(self):
        for os_name, _ in fingerprint.DIVERSE_OS:
            for screen in fingerprint.DIVERSE_SCREENS:
                with self.subTest(os=os_name, screen=screen):
                    spec = {"os": os_name, "screen": list(screen)}
                    drawn = generate_fingerprint(**fingerprint.launch_kwargs(spec))
                    self.assertEqual((drawn.screen.width, drawn.screen.height), screen)


if __name__ == "__main__":
    unittest.main()
