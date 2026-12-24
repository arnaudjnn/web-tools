"""One Chromium per mode, a few pages at a time, and no run that outlives its request.

This replaced a one-thread executor per mode around Scrapling's sync session.
A thread cannot be cancelled, and production paid for it (2026-12-23): a request
past its deadline got its 504, but its job stayed queued or kept running for
nobody. One dead site held the only `fast` slot for minutes, everything behind it
timed out too, and an unsolvable Turnstile looped on the `solve` slot for 35+
minutes. Scrapling's async session is a coroutine: cancelling it closes the page.

The rules, all of them here:
  - at most `slots` runs at once; a run that cannot start within `queue_s` is
    refused (Busy), early enough for the caller to use the other sidecar;
  - a run still going at its deadline is cancelled (Overrun);
  - a page's error costs the page, never the browser its neighbours are using;
  - a browser that died, ignores cancellation, overruns repeatedly or has served
    `max_uses` runs is retired: new runs get a fresh one at once, and the old one
    is closed when its last run ends.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("scrapling-svc")

# The browser (or its driver) is gone, as opposed to "this page failed".
_BROWSER_GONE = re.compile(
    r"Target (page, context or browser|closed|crashed)|Page crashed|has been closed|Connection closed"
    r"|Browser(Context|Type)?\.(new_page|new_context|launch)|Context manager has been closed",
    re.I,
)

OVERRUN_LIMIT = 3  # overruns in a row, with no success between them


class Busy(Exception):
    """No slot freed up in time: nothing was run."""


class Overrun(Exception):
    """The run was still going at its deadline, and was cancelled."""


class _Browser:
    def __init__(self, session: Any):
        self.session = session
        self.users = 0
        self.served = 0
        self.overruns = 0
        self.retired = False


class BrowserPool:
    # Two browsers must not launch at once in one process ("Racing with another
    # loop to spawn a process"), so the lock is shared by every pool.
    _launch_lock = asyncio.Lock()

    def __init__(
        self,
        name: str,
        open_session: Callable[[], Any],
        slots: int,
        queue_s: float,
        cancel_grace_s: float = 5.0,
        max_uses: int = 500,
    ):
        self.name = name
        self.slots = slots
        self._open_session = open_session
        self._queue_s = queue_s
        self._cancel_grace_s = cancel_grace_s
        self._max_uses = max_uses
        self._sem = asyncio.Semaphore(slots)
        self._browser: _Browser | None = None
        self._launching: asyncio.Task | None = None
        self._closing: set[asyncio.Task] = set()
        self._started: list[float] = []  # submission times of unfinished requests

    @property
    def ready(self) -> bool:
        return self._browser is not None

    def ages(self) -> list[int]:
        """Seconds since submission of every unfinished request, oldest first."""
        now = time.monotonic()
        return [round(now - t) for t in sorted(self._started)]

    async def warm(self) -> None:
        await self._current()

    async def run(self, job: Callable[[Any], Awaitable[dict]], deadline: float) -> dict:
        """`await job(session)` on this pool's browser, answered by `deadline` (monotonic)."""
        submitted = time.monotonic()
        self._started.append(submitted)
        try:
            try:
                await asyncio.wait_for(self._sem.acquire(), max(0.0, min(self._queue_s, deadline - submitted)))
            except asyncio.TimeoutError:
                raise Busy(f"all {self.slots} page slots busy for {time.monotonic() - submitted:.0f}s") from None
            try:
                return await self._bounded(job, deadline)
            finally:
                self._sem.release()
        finally:
            self._started.remove(submitted)

    async def _bounded(self, job: Callable[[Any], Awaitable[dict]], deadline: float) -> dict:
        used: list[_Browser] = []
        task = asyncio.create_task(self._on_browser(job, used))
        try:
            await asyncio.wait({task}, timeout=max(0.0, deadline - time.monotonic()))
            if task.done():
                return task.result()
        finally:
            task.cancel()  # a no-op when done; also covers our own cancellation
        # wait(), not wait_for(): a driver that ignores the cancel must not hold us.
        await asyncio.wait({task}, timeout=self._cancel_grace_s)
        if task.done() and not task.cancelled():
            task.exception()  # retrieved: the answer is the overrun either way
        for browser in used:
            browser.overruns += 1
            if not task.done():
                self._retire(browser, "ignored a cancelled run", force=True)
            elif browser.overruns >= OVERRUN_LIMIT:
                self._retire(browser, f"{browser.overruns} overruns in a row")
        raise Overrun()

    async def _on_browser(self, job: Callable[[Any], Awaitable[dict]], used: list[_Browser]) -> dict:
        browser = await self._current()
        used.append(browser)
        browser.users += 1
        try:
            result = await job(browser.session)
            browser.overruns = 0
            return result
        except Exception as e:
            if _BROWSER_GONE.search(str(e)):
                self._retire(browser, str(e).splitlines()[0][:120])
            raise
        finally:
            browser.users -= 1
            browser.served += 1
            if browser.served >= self._max_uses:
                self._retire(browser, f"served {browser.served} runs")
            self._close_if_idle(browser)

    async def _current(self) -> _Browser:
        if self._browser is not None:
            return self._browser
        if self._launching is None:
            self._launching = asyncio.create_task(self._launch())
        # Shielded: the launch is shared, one cancelled request must not kill it.
        return await asyncio.shield(self._launching)

    async def _launch(self) -> _Browser:
        try:
            async with BrowserPool._launch_lock:
                session = self._open_session()
                await session.start()
            self._browser = _Browser(session)
            log.info("browser ready mode=%s slots=%d", self.name, self.slots)
            return self._browser
        finally:
            self._launching = None

    def _retire(self, browser: _Browser, why: str, force: bool = False) -> None:
        if not browser.retired:
            browser.retired = True
            if self._browser is browser:
                self._browser = None
            log.warning("retiring %s browser: %s", self.name, why)
        if force:
            self._close(browser)

    def _close_if_idle(self, browser: _Browser) -> None:
        if browser.retired and browser.users == 0:
            self._close(browser)

    def _close(self, browser: _Browser) -> None:
        session, browser.session = browser.session, None
        if session is None:
            return

        async def close() -> None:
            try:
                await asyncio.wait_for(session.close(), 15)
            except Exception as e:  # noqa: BLE001 - it is being thrown away
                log.warning("closing a retired %s browser: %s", self.name, e or type(e).__name__)

        task = asyncio.create_task(close())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def close(self) -> None:
        if self._browser is not None:
            self._retire(self._browser, "shutdown", force=True)
        if self._closing:
            await asyncio.wait(set(self._closing))
