"""Render-browser recovery: the dead browser is closed on its own thread
(never leaked), and repeated recoveries shed the process for a clean restart."""
import asyncio
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_form_headed import RECORDED, app  # noqa: F401  (installs the stubs, imports app)


class RenderRecoveryTests(unittest.TestCase):
    def setUp(self):
        app._render_recoveries.clear()
        self.addCleanup(app._render_recoveries.clear)

    def run_render(self, fn):
        async def go():
            return await app._run_render(fn)
        return asyncio.run(go())

    def test_a_dead_browser_is_closed_before_the_thread_swap(self):
        dead = Mock(name="dead_cm")
        app._render_cm, app._render_browser = dead, Mock()
        calls = {"n": 0}

        def job():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("Target page, context or browser has been closed")
            return "ok"

        closed = []
        with patch.object(app, "_close_cm", lambda cm, label: closed.append(cm)):
            self.assertEqual(self.run_render(job), "ok")
        self.assertEqual(closed, [dead])          # closed, not leaked
        self.assertIsNone(app._render_cm)

    def test_a_render_nobody_waits_for_is_never_run(self):
        release, ran = threading.Event(), []

        async def go():
            first = asyncio.create_task(app._run_render(lambda: release.wait(5)))
            await asyncio.sleep(0.02)
            with self.assertRaises(app.HTTPException) as e:
                await app._run_render(lambda: ran.append("late"), queue_s=0.05)
            release.set()
            await first
            await app._run_render(lambda: ran.append("next"))
            return e.exception

        self.assertEqual(asyncio.run(go()).status_code, 503)
        self.assertEqual(ran, ["next"])

    def test_a_started_render_outlives_the_queue_limit(self):
        async def go():
            return await app._run_render(lambda: time.sleep(0.1) or "ok", queue_s=0.02)
        self.assertEqual(asyncio.run(go()), "ok")

    def test_other_errors_are_not_recovered(self):
        def job():
            raise ValueError("bad selector")
        with self.assertRaises(ValueError):
            self.run_render(job)
        self.assertEqual(app._render_recoveries, [])

    def test_repeated_recoveries_shed_the_process(self):
        with patch.object(app, "RENDER_RECOVERY_LIMIT", 3):
            self.assertFalse(app._note_render_recovery())
            self.assertFalse(app._note_render_recovery())
            self.assertTrue(app._note_render_recovery())

    def test_recoveries_outside_the_window_do_not_count(self):
        with patch.object(app, "RENDER_RECOVERY_LIMIT", 2), \
                patch.object(app, "RENDER_RECOVERY_WINDOW_S", 600), \
                patch.object(app.time, "monotonic", side_effect=[0.0, 1000.0]):
            self.assertFalse(app._note_render_recovery())
            self.assertFalse(app._note_render_recovery())   # the first one aged out

    def test_the_shed_is_scheduled_past_the_limit(self):
        app._render_cm = None
        calls = {"n": 0}

        def job():
            calls["n"] += 1
            if calls["n"] % 2 == 1:
                raise RuntimeError("Browser.new_page: Target closed")
            return "ok"

        scheduled = []

        async def go():
            loop = asyncio.get_running_loop()
            with patch.object(app, "RENDER_RECOVERY_LIMIT", 1), \
                    patch.object(loop, "call_later", lambda delay, fn, *a: scheduled.append((delay, a))):
                return await app._run_render(job)

        self.assertEqual(asyncio.run(go()), "ok")
        # The queue limit arms timers on the same loop; only the shed is asserted.
        self.assertEqual([s for s in scheduled if s[0] == 3.0], [(3.0, (1,))])


if __name__ == "__main__":
    unittest.main()
