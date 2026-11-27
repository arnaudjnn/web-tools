"""prelude: session warm-up pages visited on the form's own context.

Seeds parent-domain cookies and gives the scorer a prior-navigation history
a direct form hit lacks. A failed step never fails the run — the form itself
is the only mandatory navigation.
"""
import random
import unittest
from unittest.mock import Mock

from test_form_headed import app  # noqa: F401  (installs the stubs, imports app)

import form_flow


def run(steps, page=None, diagnostics=None):
    page = page if page is not None else Mock()
    diagnostics = diagnostics if diagnostics is not None else {}
    live = form_flow.FormLive()
    form_flow._run_prelude(page, steps, lambda *a: 600_000, live, diagnostics)
    return page, diagnostics


class PreludeTests(unittest.TestCase):
    def test_each_step_navigates_then_dwells(self):
        page, diagnostics = run([
            {"url": "https://www.google.com/", "dwell_ms": 10_000},
            {"url": "https://atoka.io/it/", "dwell_ms": 20_000, "scroll": True},
        ])
        self.assertEqual([c.args[0] for c in page.goto.call_args_list],
                         ["https://www.google.com/", "https://atoka.io/it/"])
        # Dwell ±30% of the named value.
        waits = [c.args[0] for c in page.wait_for_timeout.call_args_list]
        self.assertTrue(any(7_000 <= w <= 13_000 for w in waits))
        self.assertTrue(any(14_000 <= w <= 26_000 for w in waits))
        self.assertEqual(diagnostics["prelude"],
                         ["https://www.google.com/", "https://atoka.io/it/"])

    def test_scroll_steps_wheel_then_dwell_the_rest(self):
        page, _ = run([{"url": "https://atoka.io/it/", "dwell_ms": 20_000, "scroll": True}])
        # Lazy scroll: 2+ wheel dispatches over at most ~7 s, never instant.
        self.assertGreaterEqual(page.mouse.wheel.call_count, 2)
        gaps = [c.args[0] for c in page.wait_for_timeout.call_args_list][: page.mouse.wheel.call_count]
        self.assertTrue(all(g >= 250 for g in gaps))

    def test_a_failed_step_never_fails_the_run(self):
        page = Mock()
        page.goto.side_effect = [Exception("net::ERR_ABORTED"), Mock()]
        _, diagnostics = run([
            {"url": "https://down.example/", "dwell_ms": 10_000},
            {"url": "https://up.example/", "dwell_ms": 10_000},
        ], page=page)
        self.assertEqual(diagnostics["prelude"], ["https://up.example/"])

    def test_non_http_urls_are_skipped(self):
        page, diagnostics = run([{"url": "javascript:alert(1)"}, {"url": ""}])
        page.goto.assert_not_called()
        self.assertNotIn("prelude", diagnostics)

    def test_no_dwell_named_uses_the_default_window(self):
        random.seed(7)
        page, _ = run([{"url": "https://www.google.com/"}])
        waits = [c.args[0] for c in page.wait_for_timeout.call_args_list]
        self.assertTrue(any(7_000 <= w <= 39_000 for w in waits))

    def test_dwell_mark_threshold_covers_a_slow_dwell(self):
        live = form_flow.FormLive()
        seen = []
        original = live.mark
        live.mark = lambda name, *a: (seen.append((name, a)), original(name, *a))
        page = Mock()
        form_flow._run_prelude(page, [{"url": "https://x.test/", "dwell_ms": 100_000}],
                               lambda *a: 600_000, live, {})
        dwell_marks = [t for n, t in seen if n == "prelude dwell"]
        self.assertEqual(len(dwell_marks), 1)
        self.assertGreaterEqual(dwell_marks[0][0], 100.0 * 0.7 + 8.0)


if __name__ == "__main__":
    unittest.main()
