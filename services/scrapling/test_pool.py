"""The page pool's rules (pool.py), each one a production failure of 2026-12-23.

No browser: a fake session whose jobs are plain coroutines.
"""

import asyncio
import time
import unittest

from pool import OVERRUN_LIMIT, BrowserPool, Busy, Overrun


class FakeSession:
    def __init__(self, fail=None):
        self.fail, self.started, self.closed = fail, False, False

    async def start(self):
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError(self.fail)
        self.started = True

    async def close(self):
        self.closed = True


def job(seconds=0.0, error=None, log=None):
    async def run(session):
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            if log is not None:
                log.append("cancelled")
            raise
        if log is not None:
            log.append("done")
        if error:
            raise RuntimeError(error)
        return {"session": session}

    return run


def soon(seconds=5.0):
    return time.monotonic() + seconds


class Pool(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        BrowserPool._launch_lock = asyncio.Lock()
        self.sessions = []

    def pool(self, slots=1, queue_s=1.0, **kw):
        def open_session():
            self.sessions.append(FakeSession())
            return self.sessions[-1]

        return BrowserPool("fast", open_session, slots, queue_s, **{"cancel_grace_s": 0.05, **kw})

    async def test_runs_share_one_browser_and_overlap_up_to_the_slots(self):
        pool = self.pool(slots=3)
        t = time.monotonic()
        await asyncio.gather(*(pool.run(job(0.1), soon()) for _ in range(3)))
        self.assertLess(time.monotonic() - t, 0.25)
        self.assertEqual(len(self.sessions), 1)

    async def test_an_overdue_run_is_cancelled_and_frees_its_slot(self):
        pool, log = self.pool(), []
        with self.assertRaises(Overrun):
            await pool.run(job(60, log=log), soon(0.05))
        self.assertEqual(log, ["cancelled"])
        self.assertEqual((await pool.run(job(), soon(0.5)))["session"], self.sessions[0])
        self.assertEqual(pool.ages(), [])

    async def test_a_request_that_gave_up_queueing_never_runs(self):
        pool, log = self.pool(queue_s=0.05), []
        first = asyncio.create_task(pool.run(job(0.2), soon()))
        await asyncio.sleep(0.01)
        with self.assertRaises(Busy):
            await pool.run(job(log=log), soon())
        await first
        await asyncio.sleep(0.05)
        self.assertEqual(log, [])

    async def test_a_page_error_keeps_the_browser_its_neighbours_use(self):
        pool = self.pool(slots=2)
        ok = asyncio.create_task(pool.run(job(0.05), soon()))
        with self.assertRaisesRegex(RuntimeError, "NAME_NOT_RESOLVED"):
            await pool.run(job(error="Page.goto: net::ERR_NAME_NOT_RESOLVED"), soon())
        await ok
        await pool.run(job(), soon())
        self.assertEqual(len(self.sessions), 1)

    async def test_a_dead_browser_is_replaced_and_closed_after_its_last_run(self):
        pool = self.pool(slots=2)
        neighbour = asyncio.create_task(pool.run(job(0.1), soon()))
        await asyncio.sleep(0.01)
        with self.assertRaises(RuntimeError):
            await pool.run(job(error="BrowserContext.new_page: Target crashed"), soon())
        self.assertIs((await pool.run(job(), soon()))["session"], self.sessions[1])
        self.assertFalse(self.sessions[0].closed)
        self.assertIs((await neighbour)["session"], self.sessions[0])
        await asyncio.sleep(0.01)
        self.assertTrue(self.sessions[0].closed)
        self.assertFalse(self.sessions[1].closed)

    async def test_a_run_that_ignores_cancellation_costs_the_browser_not_the_slot(self):
        pool, release = self.pool(), asyncio.Event()

        async def stubborn(_session):
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass
            return {}

        with self.assertRaises(Overrun):
            await pool.run(stubborn, soon(0.02))
        await asyncio.sleep(0.01)
        self.assertTrue(self.sessions[0].closed)
        self.assertIs((await pool.run(job(), soon()))["session"], self.sessions[1])
        release.set()

    async def test_repeated_overruns_retire_a_hung_browser(self):
        pool = self.pool()
        for _ in range(OVERRUN_LIMIT):
            with self.assertRaises(Overrun):
                await pool.run(job(60), soon(0.01))
        self.assertIs((await pool.run(job(), soon()))["session"], self.sessions[1])

    async def test_a_browser_is_renewed_after_max_uses(self):
        pool = self.pool(max_uses=2)
        for _ in range(3):
            await pool.run(job(), soon())
        self.assertEqual(len(self.sessions), 2)
        self.assertTrue(self.sessions[0].closed)

    async def test_a_failed_launch_is_retried_by_the_next_request(self):
        sessions = [FakeSession(fail="no display"), FakeSession()]
        pool = BrowserPool("fast", lambda: sessions.pop(0), 1, 1.0)
        with self.assertRaisesRegex(RuntimeError, "no display"):
            await pool.run(job(), soon())
        self.assertFalse(pool.ready)
        await pool.run(job(), soon())
        self.assertTrue(pool.ready)

    async def test_close_ends_the_browser(self):
        pool = self.pool()
        await pool.warm()
        await pool.close()
        self.assertTrue(self.sessions[0].closed)


if __name__ == "__main__":
    unittest.main()
