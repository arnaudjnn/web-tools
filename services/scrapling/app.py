"""
Scrapling sidecar — fetch, render and capture for the pages a plain browser cannot reach.

POST /fetch      { url, mode?, network_idle?, timeout_ms?, disable_resources?, wait_ms? }
             → { status, url, html, size, mode, escalated }
POST /markdown   { html, url, filter?, css_selector? }   → { markdown }   (no browser)
POST /raw        { url, mode?, timeout_ms? } → { status, url, body, size, mode } (no browser)
POST /sitemap    { url, max_sitemaps?, limit?, timeout_ms? } → { urls, sitemaps_read, truncated } (no browser)
POST /screenshot { url, mode?, full_page?, wait_ms?, timeout_ms? }        → { status, url, b64 }
POST /pdf        { url, html?, wait_ms?, timeout_ms?, format?, landscape? } → { status, url, b64 }
POST /eval       { url, scripts, mode?, wait_ms?, timeout_ms? }           → { status, url, results }
GET  /healthz    → also reports busy_age_s: submission age of in-flight runs per mode.
                   A slot whose age keeps growing is a wedged driver — see _execute.

Markdown lives here because it is pure CPU: Scrapling's own Convertor (noise-tag
strip + prompt-injection sanitize + markdownify), then a urljoin pass so relative
links resolve against the final URL (or <base href>). The pin is 0.4.14, whose
Response has no `.markdown()` yet (0.4.15+), so the Convertor methods are called
directly. The toolkit has a local fallback renderer for when this is down.

This service owns the residential egress and the challenge solving; the
platform's own datacenter IP burns out on LinkedIn (3/6 → 0/6 over 18 fetches,
all HTTP 999).

Three modes, because the failure modes are different and so are their costs
-------------------------------------------------------------------------
Measured 2026-08-12, same browser engine throughout:

  FAST     direct, no solve, no subresources
           ordinary pages 0.7-1.9s · socialblade 200 · linkedin 999 · trustpilot 403
  STEALTH  residential proxy, no solve
           linkedin 34/36 (94%) @ ~2.9s  (direct decays to 0/6 HTTP 999)
  SOLVE    direct, solve_cloudflare, subresources loaded
           clears an unattended JS challenge; CANNOT clear a managed Turnstile,
           where it loops until the fetch cap (see SOLVE_HOSTS)

FAST is the default rather than SOLVE, even though SOLVE is a superset
functionally, because solve_cloudflare is not free and not always bounded:
  - ~2x latency on ordinary pages (gorgias.com 1.9s → 4.0s, HN 0.7s → 1.4s).
  - On a challenge it CANNOT solve it hangs for the entire timeout rather than
    failing fast — measured `Locator.bounding_box: Timeout 120000ms exceeded`
    on a site FAST rejects in 0.3s. Each mode owns a single-slot executor, so
    one such page would block every other request for that mode in this worker.
So we pay for solving only when we see a challenge: an auto-routed request that
comes back looking challenged is retried once in SOLVE (see `escalated`).

Note the Trustpilot 403 is NOT an IP problem — an unproxied fetch from a
residential home IP returned the identical 970-byte "Verifying Connection"
body, so it is the challenge, which is what SOLVE handles. And SOLVE
deliberately does not use the proxy: solving through a rotating residential
exit measured 1/2 with a 32.9s outlier, vs 2/2 at 1.9-4.1s direct.

Scrapling refuses per-fetch `proxy=` overrides and solve_cloudflare is fixed at
session construction, so modes cannot be per-request arguments on one session —
each is its own session, built lazily.

Threading model
---------------
- uvicorn --workers N forks N independent Python processes.
- Each worker lazily builds at most one session PER MODE it actually sees, so a
  worker that only serves FAST pays for one browser, not three.
- Each mode gets its own single-slot ThreadPoolExecutor: Patchright's greenlet
  plumbing requires every call for a session to stay on one OS thread, and a
  shared executor would serialise unrelated modes behind each other.
- Worst case per worker is 3 browsers, so WORKERS is deliberately lower than it
  would be for a single-session service. Budget ~200-300MB per live browser.
"""

from __future__ import annotations

import asyncio
import base64
import httpx
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from functools import partial
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from scrapling.engines.toolbelt.proxy_rotation import ProxyRotator
from scrapling.fetchers import StealthySession


PROXY_URL = os.environ.get("PROXY_URL", "")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("scrapling-svc")


def _secrets_from(proxy_url: str) -> list[str]:
    """The credentials inside PROXY_URL (user:pass@host), to mask in logs."""
    m = re.match(r"^[a-z]+://([^:@/]+):([^@/]+)@", proxy_url or "")
    return [m.group(2)] if m else []


_LOG_SECRETS = _secrets_from(PROXY_URL)
_PASSWORD_FIELD = re.compile(r"""(['"]password['"]\s*:\s*['"])[^'"]+(['"])""")
_URL_CREDENTIALS = re.compile(r"(://[^:/@\s]+:)[^@/\s]+@")


def redact(text: str) -> str:
    """Mask proxy credentials in a log line.

    The scrapling library logs a failing proxy as its whole config dict,
    password included ("Proxy '{'server': ..., 'password': '...'}' failed"),
    through its own handler, so a filter on ours would not see it. Masked here
    for every logger via the record factory below.
    """
    for secret in _LOG_SECRETS:
        text = text.replace(secret, "***")
    text = _PASSWORD_FIELD.sub(r"\1***\2", text)
    return _URL_CREDENTIALS.sub(r"\1***@", text)


_make_record = logging.getLogRecordFactory()


def _redacting_record(*args, **kwargs):
    record = _make_record(*args, **kwargs)
    try:
        message = record.getMessage()
    except Exception:
        return record
    clean = redact(message)
    if clean != message:
        record.msg, record.args = clean, ()
    return record


logging.setLogRecordFactory(_redacting_record)


class Mode(str, Enum):
    # Direct, no challenge solving, subresources blocked. Fastest; the default.
    FAST = "fast"
    # Residential proxy. For IP-reputation walls (LinkedIn HTTP 999) where the
    # block is *who you are* rather than a challenge to solve.
    STEALTH = "stealth"
    # Direct + solve the JS challenge + load subresources (a challenge needs its
    # own CSS/JS to run). For Cloudflare-style "Verifying Connection" walls.
    SOLVE = "solve"


# Hosts whose correct mode we have measured and which FAST cannot serve at all.
# Everything else starts at FAST and escalates to SOLVE only if it looks
# challenged, so an unlisted host never pays the solve tax up front.
#
# web.archive.org joins LinkedIn here for a measured network reason, not a bot
# one: this project's datacenter egress is silently DROPPED there (verified
# 2026-09-27 — wget from the Tools container and /fetch from this sidecar both
# hang; the same URL answers in ~1s from a laptop and in ~11s through the
# residential exit). Only the residential path reaches it at all.
STEALTH_HOSTS = ("linkedin.com", "web.archive.org")

# Hosts that must START at SOLVE, because escalation can never rescue them: they
# answer FAST with HTTP 200, so nothing looks challenged, yet the body is wrong.
#
# Empty, and that is a finding rather than an oversight. trustpilot.com lived here
# — FAST returns a ~965KB page whose review data sits only in embedded JSON with
# no rendered /users/ anchors, so the markdown parsed as zero reviews on a page
# that had 24. SOLVE fixed that until Trustpilot moved to a *managed* Cloudflare
# Turnstile, which this solver cannot clear: it loops "captcha is still present,
# solving again" until the fetch cap, every time. web-tools now routes that host to
# Camoufox, which renders the full page behind a forced 20s wait.
#
# Before adding a host, confirm SOLVE actually CLEARS it — not merely that FAST is
# refused. An unsolvable challenge here costs the full MAX_FETCH_MS per request and
# blocks the solve executor behind it.
SOLVE_HOSTS: tuple[str, ...] = ()

# Hosts that must NEVER be escalated to SOLVE, even when the response looks like
# a challenge. trustpilot.com lived here as a measurement, not a guess: on
# 2026-09-27 one auto-routed fetch escalated into the managed-Turnstile solve
# loop and wedged the WHOLE worker — for minutes afterwards no request on any
# mode completed, including a plain fast fetch of example.com that normally
# answers in 0.5s, and no log line appeared (the solve attempt holds the driver
# while the queue behind it starves). fast alone answers trustpilot in 0.7s with
# the 970-byte interstitial; the page that renders is Camoufox's job now, which
# is where web-tools routes the host. An unsolvable challenge here costs the
# full fetch cap AND the worker; a skipped escalation costs one useless 403.
NEVER_ESCALATE_HOSTS: tuple[str, ...] = ("trustpilot.com",)


# Hard ceiling on any browser run. The challenge solver can block well past its
# own deadline (measured `Locator.bounding_box: Timeout 120000ms exceeded`), and
# each mode has a single-slot executor — so one unbounded run stalls every later
# request for that mode. Requests above it are REJECTED (422), not silently
# capped: the toolkit schemas use the same number (MAX_FETCH_TIMEOUT_MS, kept
# equal by a test).
MAX_FETCH_MS = 90_000

# Slack on top of a request's timeout_ms before its hard deadline fires: queue
# wait (a single-slot executor can sit behind one slow job) plus transport. ONE
# deadline per request, escalation included. The toolkit client aborts at
# timeout+25s, so this MUST stay below 25s — otherwise the caller sees an
# aborted socket instead of the honest answer produced here.
HARD_DEADLINE_SLACK_S = 20

# An escalation is only attempted when at least this much browser time is left
# inside the request's deadline; less cannot plausibly clear a challenge.
MIN_ESCALATION_MS = 10_000


def _host_matches(host: str, suffixes: tuple[str, ...]) -> bool:
    return any(host == s or host.endswith("." + s) for s in suffixes)


def pick_mode(url: str) -> Mode:
    host = (urlsplit(url).hostname or "").lower()
    if _host_matches(host, STEALTH_HOSTS):
        return Mode.STEALTH
    if _host_matches(host, SOLVE_HOSTS):
        return Mode.SOLVE
    return Mode.FAST


# Interstitials that mean "solve the challenge", not "this page is forbidden".
# Matched against the returned body, which is short for a challenge page.
_CHALLENGE_MARKERS = (
    "just a moment",
    "verifying connection",
    "verifying you are human",
    "attention required! | cloudflare",
    "checking your browser",
    "cf-browser-verification",
    "cf_chl_opt",
)


def looks_like_challenge(status: int, html: str) -> bool:
    """A challenge wall we could plausibly solve, as opposed to a hard block.

    Challenge pages are small and carry a known interstitial title; a genuine
    403/404 from the origin does not. Requiring both keeps us from burning a
    120s solve attempt on a page that is simply forbidden.
    """
    if status not in (403, 429, 503):
        return False
    if len(html) > 200_000:  # a real page, not an interstitial
        return False
    lowered = html.lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


_executors: dict[Mode, ThreadPoolExecutor] = {
    m: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"scrapling-{m.value}")
    for m in Mode
}
_sessions: dict[Mode, StealthySession] = {}

# Submission timestamps of runs that have been handed to an executor but have not
# completed — INCLUDING time spent queued behind a single-slot slot's current job.
# This is the observability for the one failure mode no timeout reaches: a driver
# that never returns. asyncio.wait gives the CALLER its deadline, but the thread
# keeps running, so healthz reports the oldest age per mode and a slot that keeps
# growing is a wedged driver rather than a busy one. See _execute.
_inflight: dict[Mode, list[float]] = {}


def _ensure_session_in_worker(mode: Mode) -> StealthySession:
    """Build this mode's session lazily, inside its own worker thread."""
    session = _sessions.get(mode)
    if session is not None:
        return session

    if mode is Mode.STEALTH:
        proxy = parse_proxy(PROXY_URL)
        if proxy is None:
            raise RuntimeError(
                "PROXY_URL must be set as http://user:pass@host:port for mode=stealth"
            )
        s = StealthySession(
            headless=True,
            solve_cloudflare=False,
            proxy_rotator=ProxyRotator(proxies=[proxy]),
        )
    elif mode is Mode.SOLVE:
        s = StealthySession(headless=True, solve_cloudflare=True)
    else:
        s = StealthySession(headless=True, solve_cloudflare=False)

    s.__enter__()
    _sessions[mode] = s
    log.info("session initialised pid=%d mode=%s", os.getpid(), mode.value)
    return s


def parse_proxy(url: str):
    """Convert "http://user:pass@host:port" into Scrapling's dict form."""
    if not url:
        return None
    m = re.match(r"^(https?)://([^:]+):([^@]+)@(.+)$", url)
    if not m:
        return None
    return {
        "server": f"{m.group(1)}://{m.group(4)}",
        "username": m.group(2),
        "password": m.group(3),
    }


def _discard_session(mode: Mode) -> None:
    """Tear down a mode's session so the next request builds a fresh one.

    A raised fetch does not leave a usable session behind: Patchright's sync API
    is driven from this one pinned thread, and once a call blows up mid-flight the
    driver can be left in a state where every subsequent fetch on that session
    hangs instead of erroring. Observed exactly that after Scrapling raised "No
    Cloudflare challenge found" — the service kept accepting connections and
    answering nothing, so callers saw an 85s timeout rather than a failure, and
    the whole sidecar looked dead while the process was fine.

    So an error always costs us the session, never the worker.
    """
    session = _sessions.pop(mode, None)
    if session is None:
        return
    try:
        session.__exit__(None, None, None)
    except Exception as e:  # noqa: BLE001 - teardown must not mask the real error
        log.warning("discarding %s session raised on close: %s", mode.value, e)
    log.info("discarded %s session; next request rebuilds it", mode.value)


def _do_fetch(mode: Mode, req_url: str, network_idle: bool, timeout_ms: int,
              disable_resources: bool, wait_ms: int = 0) -> dict:
    """Runs inside this mode's single-thread executor."""
    session = _ensure_session_in_worker(mode)
    try:
        page = session.fetch(
            req_url,
            network_idle=network_idle,
            timeout=timeout_ms,
            disable_resources=disable_resources,
            wait=wait_ms,
        )
    except Exception:
        _discard_session(mode)
        raise
    return {
        "status": page.status,
        "url": page.url,
        "html": page.html_content,
        "size": len(page.html_content),
        "mode": mode.value,
    }


app = FastAPI(title="scrapling-svc", version="1.0.0")

# POST /agent (web_agent) lives in agent.py; it runs browser-use in its own venv
# and process, so nothing above this line is shared with it.
from agent import router as agent_router  # noqa: E402

app.include_router(agent_router)


class FetchRequest(BaseModel):
    url: str = Field(..., description="Absolute URL to fetch")
    mode: Mode | None = Field(
        None,
        description="fast = direct (default). stealth = residential proxy, for IP walls "
                    "like LinkedIn. solve = direct + solve the JS challenge, for "
                    "Cloudflare-style walls. Omit to pick by host and auto-escalate to "
                    "solve if the response looks challenged.",
    )
    network_idle: bool = Field(False, description="Wait for network idle before returning")
    disable_resources: bool | None = Field(
        None,
        description="Block images/CSS/fonts. Defaults to False for solve (a challenge needs "
                    "its subresources) and True otherwise.",
    )
    timeout_ms: int = Field(60_000, ge=1_000, le=MAX_FETCH_MS)
    wait_ms: int = Field(
        0,
        ge=0,
        le=60_000,
        description="Extra settle time after the page is stable, before capture/return",
    )


class FetchResponse(BaseModel):
    status: int
    url: str
    html: str
    size: int
    mode: str
    escalated: bool = False


# Modes worth paying for before the first request arrives. A browser launch costs
# tens of seconds on a cold container, and the caller's budget is finite: web-tools
# aborts a fetch at timeout+25s and falls back to the other sidecar. So a cold
# start does not merely feel slow, it silently downgrades the result — the wrong
# exit and fingerprint for the host.
#
# SOLVE is deliberately not pre-warmed: nothing routes to it by host any more, it is
# only reached by escalation, and it is the most expensive session to build.
PREWARM = (Mode.FAST, Mode.STEALTH)


@app.on_event("startup")
async def _prewarm() -> None:
    """Build the hot sessions in the background, without blocking startup.

    Fire-and-forget on purpose: the container must report ready immediately, and a
    warm that fails (no PROXY_URL, for instance) has to degrade to lazy building
    rather than stop the service from serving the modes that do work.
    """
    loop = asyncio.get_running_loop()

    async def warm_all() -> None:
        # SEQUENTIALLY. Launching two browsers at once from one process fails with
        # "Racing with another loop to spawn a process" — Patchright cannot spawn
        # concurrently even from separate executor threads. Warming them in
        # parallel cost the stealth session on the first attempt at this, which is
        # the LinkedIn path and the one most worth having warm.
        for mode in PREWARM:
            try:
                await loop.run_in_executor(_executors[mode], _ensure_session_in_worker, mode)
                log.info("prewarmed %s", mode.value)
            except Exception as e:  # noqa: BLE001 - never fatal
                log.warning("prewarm %s failed (will build lazily): %s", mode.value, e)

    asyncio.create_task(warm_all())


@app.get("/healthz")
def healthz():
    now = time.monotonic()
    return {
        "ok": True,
        "pid": os.getpid(),
        "sessions_ready": sorted(m.value for m in _sessions),
        "proxy_configured": bool(PROXY_URL),
        # Seconds since submission of the OLDEST unfinished run per mode. A mode
        # absent here is idle; a mode sitting at hundreds of seconds is wedged
        # (its driver never returned) and the container needs a restart.
        "busy_age_s": {
            m.value: [round(now - ts) for ts in sorted(starts)]
            for m, starts in _inflight.items()
            if starts
        },
    }


def _deadline_for(timeout_ms: int) -> float:
    """The monotonic instant by which a request with this timeout must answer."""
    return time.monotonic() + timeout_ms / 1000 + HARD_DEADLINE_SLACK_S


async def _execute(
    mode: Mode, timeout_ms: int, fn: Callable[[], dict], deadline: float | None = None
) -> dict:
    """Run fn on mode's single-slot executor with a caller-facing hard deadline.

    `deadline` (monotonic) defaults to now + timeout + slack; a request that
    makes several runs (escalation) passes its one deadline to each.

    asyncio.wait bounds the WAIT, not the thread: on timeout the caller gets a
    504 while the executor keeps running (Python cannot kill a thread). That is
    deliberate — the alternative is what happened before this existed, when the
    caller waited forever. The thread's refusal to finish stays observable
    through healthz `busy_age_s`, which is the signal for a restart.
    """
    loop = asyncio.get_running_loop()
    fut = loop.run_in_executor(_executors[mode], fn)
    started = time.monotonic()
    _inflight.setdefault(mode, []).append(started)

    def _done(_f: asyncio.Future) -> None:
        starts = _inflight.get(mode)
        if starts and started in starts:
            starts.remove(started)
        if starts == []:
            _inflight.pop(mode, None)

    fut.add_done_callback(_done)
    if deadline is None:
        deadline = _deadline_for(timeout_ms)
    done, _pending = await asyncio.wait({fut}, timeout=max(0.0, deadline - time.monotonic()))
    if not done:
        log.error(
            "hard deadline exceeded mode=%s timeout_ms=%d (driver may be wedged)",
            mode.value,
            timeout_ms,
        )
        raise HTTPException(
            status_code=504,
            detail=(
                f"[{mode.value}] hard deadline exceeded (timeout_ms={timeout_ms} + "
                f"{HARD_DEADLINE_SLACK_S}s slack); the browser driver may be wedged "
                "(healthz busy_age_s)"
            ),
        )
    return fut.result()


async def _run(mode: Mode, req: FetchRequest, timeout_ms: int, deadline: float) -> dict:
    disable_resources = (
        req.disable_resources
        if req.disable_resources is not None
        else (mode is not Mode.SOLVE)
    )
    return await _execute(
        mode,
        timeout_ms,
        partial(
            _do_fetch, mode, req.url, req.network_idle, timeout_ms,
            disable_resources, req.wait_ms,
        ),
        deadline,
    )


def escalation_budget_ms(deadline: float, now: float) -> int:
    """Browser time left for an escalation inside the request's deadline.

    The second run must finish (queue, teardown, transport) before the same
    deadline the first one had, so it gets what is left minus the slack, and
    nothing at all when that is too little to clear a challenge.
    """
    left = int((deadline - now - HARD_DEADLINE_SLACK_S / 2) * 1000)
    return left if left >= MIN_ESCALATION_MS else 0


@app.post("/fetch", response_model=FetchResponse)
async def fetch(req: FetchRequest):
    explicit = req.mode is not None
    mode = req.mode or pick_mode(req.url)
    # One deadline for the whole request, escalation included: two runs of
    # timeout+slack each used to outlast the client's timeout+25s abort.
    deadline = _deadline_for(req.timeout_ms)

    try:
        data = await _run(mode, req, req.timeout_ms, deadline)
    except HTTPException:
        raise
    except Exception as e:
        log.exception("fetch failed url=%s mode=%s", req.url, mode.value)
        raise HTTPException(status_code=502, detail=f"[{mode.value}] {e}")

    # Only escalate when we chose the mode ourselves — an explicit mode is the
    # caller's decision and we should not silently spend a second fetch on it —
    # and never for a host whose challenge this solver cannot clear (see
    # NEVER_ESCALATE_HOSTS: solving it wedges the worker, not just the request).
    host = (urlsplit(req.url).hostname or "").lower()
    if (
        not explicit
        and mode is not Mode.SOLVE
        and not _host_matches(host, NEVER_ESCALATE_HOSTS)
        and looks_like_challenge(data["status"], data["html"])
    ):
        budget_ms = escalation_budget_ms(deadline, time.monotonic())
        if not budget_ms:
            log.info("not escalating url=%s: too little of the deadline left", req.url)
            return FetchResponse(**data, escalated=False)
        log.info("escalating to solve url=%s (status=%s, %dms)", req.url, data["status"], budget_ms)
        try:
            solved = await _run(Mode.SOLVE, req, budget_ms, deadline)
        except Exception as e:
            # Keep the original response rather than turning a usable 403 body
            # into a 502 — the caller can still inspect it. Scrapling raises "No
            # Cloudflare challenge found" here whenever the wall is some other
            # vendor's, which is common and not fatal; _do_fetch has already
            # discarded the solve session, so the next attempt starts clean.
            log.warning("escalation to solve failed url=%s: %s", req.url, e)
            return FetchResponse(**data, escalated=False)
        return FetchResponse(**solved, escalated=True)

    return FetchResponse(**data, escalated=False)


# ── Markdown: pure CPU, no browser ──────────────────────────────────

class MarkdownRequest(BaseModel):
    html: str = Field(..., description="HTML to convert")
    url: str = Field(
        ...,
        description="URL the HTML was fetched from; relative links resolve against it "
                    "(or against the document's own <base href> if it declares one)",
    )
    filter: str = Field(
        "fit",
        description="fit = <body> content only (default); raw = whole document. "
                    "Both strip scripts/styles/hidden (prompt-injection) content.",
    )
    css_selector: str | None = Field(
        None, description="Convert only elements matching this selector (overrides filter scope)"
    )


class MarkdownResponse(BaseModel):
    markdown: str


_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")
_MD_LINK_RE = re.compile(r"\]\(([^)\s]+)([^)]*)\)")


def _absolutize_links(md: str, base: str) -> str:
    """Resolve relative markdown link/image targets against `base`.

    markdownify emits hrefs verbatim, so a page whose links are `/users/abc`
    comes out with links no consumer can follow — it reads as a page with no
    links at all. Scheme'd targets (http:, mailto:, data:, …) are left alone.
    """

    def repl(mo: re.Match) -> str:
        target, rest = mo.group(1), mo.group(2)
        if _SCHEME_RE.match(target):
            return mo.group(0)
        try:
            return "](" + urljoin(base, target) + rest + ")"
        except ValueError:
            return mo.group(0)

    return _MD_LINK_RE.sub(repl, md)


def _render_markdown(html: str, url: str, filt: str, css_selector: str | None) -> str:
    from scrapling.core.shell import Convertor
    from scrapling.engines.toolbelt.custom import Response as SResponse

    # A document that declares its own <base href> has already chosen the origin
    # its relative links belong to; overriding it would break rebased links.
    base = url
    m = re.search(r"<base\s[^>]*href=[\"']([^\"']+)", html, re.I)
    if m:
        base = urljoin(url, m.group(1))

    # method="MD" only decorates the synthetic response's log line, so renders
    # are distinguishable from real fetches in the log.
    sr = SResponse(
        url=url, content=html, status=200, reason="OK",
        cookies={}, headers={}, request_headers={}, method="MD",
    )
    page = (sr.css("body").first or sr) if filt == "fit" else sr
    page = Convertor._sanitize_for_ai(Convertor._strip_noise_tags(page))
    pages = [page] if not css_selector else list(page.css(css_selector))
    md = "".join(Convertor._convert_to_markdown(p.html_content) for p in pages)
    return _absolutize_links(md, base)


@app.post("/markdown", response_model=MarkdownResponse)
def markdown_endpoint(req: MarkdownRequest):
    if req.filter not in ("raw", "fit"):
        raise HTTPException(status_code=422, detail="filter must be 'raw' or 'fit'")
    try:
        return MarkdownResponse(
            markdown=_render_markdown(req.html, req.url, req.filter, req.css_selector)
        )
    except ModuleNotFoundError as e:
        raise HTTPException(status_code=500, detail=f"markdown dependency missing: {e}")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - hostile/broken HTML must not kill the worker
        log.exception("markdown render failed url=%s", req.url)
        raise HTTPException(status_code=422, detail=f"markdown render failed: {e}")


# ── Plain HTTP: /raw ─────────────────────────────────────────────────
#
# A GET with no browser: the CDX API answers JSON, archived pages are static
# HTML, and neither can clear a challenge — so unlike /fetch there is no
# escalation, and a 403 comes back as a status for the caller to judge. It
# still runs on the mode's slot (one in-flight egress per exit, and the same
# deadline/busy_age_s bookkeeping as everything else).


class RawRequest(BaseModel):
    url: str = Field(..., description="Absolute URL to GET")
    mode: Mode | None = Field(
        None,
        description="fast = direct (default). stealth = residential proxy. "
                    "Omit to pick by host.",
    )
    timeout_ms: int = Field(60_000, ge=1_000, le=MAX_FETCH_MS)


class RawResponse(BaseModel):
    status: int
    url: str = Field(..., description="Final URL after redirects")
    body: str
    size: int
    mode: str


_RAW_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _do_raw(url: str, timeout_ms: int, mode: Mode) -> dict:
    """Text bodies only — HTML/JSON is what this endpoint exists for; a binary
    would be mangled by `.text`. Redirects are followed because wayback 302s to
    the canonical timestamp, and relative links resolve against the FINAL url.
    """
    if mode is Mode.STEALTH and not PROXY_URL:
        raise RuntimeError(
            "PROXY_URL must be set as http://user:pass@host:port for mode=stealth"
        )
    r = httpx.get(
        url,
        proxy=PROXY_URL if mode is Mode.STEALTH else None,
        follow_redirects=True,
        timeout=timeout_ms / 1000,
        headers={"User-Agent": _RAW_UA},
    )
    body = r.text
    return {
        "status": r.status_code,
        "url": str(r.url),
        "body": body,
        "size": len(body.encode("utf-8", "replace")),
    }


@app.post("/raw", response_model=RawResponse)
async def raw(req: RawRequest):
    mode = req.mode or pick_mode(req.url)
    timeout_ms = req.timeout_ms
    try:
        data = await _execute(
            mode, timeout_ms, partial(_do_raw, req.url, timeout_ms, mode)
        )
    except HTTPException:
        raise
    except Exception as e:
        log.exception("raw failed url=%s mode=%s", req.url, mode.value)
        raise HTTPException(status_code=502, detail=f"[{mode.value}] {e}")
    return RawResponse(**data, mode=mode.value)


# ── Sitemaps: /sitemap ───────────────────────────────────────────────
#
# web_map's sitemap half (Firecrawl's /map). The parsing is Scrapling's own
# SitemapSpider (lxml, gzip with its 64 MiB bomb cap, <sitemapindex> vs
# <urlset>) and the robots.txt reading is protego, Scrapling's dependency —
# borrowed method by method, because a whole Spider engine for one site's
# sitemaps is a crawl framework to answer a lookup.
#
# Unlike /raw this does NOT take the mode's slot: a sitemap GET is plain HTTP on
# the direct exit, and queueing it behind a 60 s browser render on the same slot
# is what made web_map time out when the toolkit read sitemaps through /raw. The
# children of an index are fetched SITEMAP_CONCURRENCY at a time under one deadline.

SITEMAP_CONCURRENCY = 4


class SitemapRequest(BaseModel):
    url: str = Field(..., description="The site's root URL")
    max_sitemaps: int = Field(10, ge=1, le=50, description="Sitemap files read at most")
    limit: int = Field(5000, ge=1, le=5000, description="URLs returned at most")
    timeout_ms: int = Field(30_000, ge=1_000, le=MAX_FETCH_MS, description="Deadline for the whole read")


class SitemapResponse(BaseModel):
    urls: list[str]
    sitemaps_read: int
    truncated: bool = Field(..., description="Stopped at max_sitemaps, limit or the deadline with sitemaps left")


def _scrapling_sitemap_parser():
    """Scrapling's SitemapSpider parsing, bound to a plain object (no crawl engine)."""
    from scrapling.spiders.templates.sitemap import SitemapSpider

    class _Parser:
        sitemap_alternate_links = False
        logger = log
        _get_type = staticmethod(SitemapSpider._get_type)
        _extract_urls = SitemapSpider._extract_urls
        _sm_body = SitemapSpider._sm_body

    p = _Parser()
    return lambda body, content_type: p._sm_body(body, content_type)


def _protego_sitemaps(text: str) -> list[str]:
    from protego import Protego

    try:
        return list(Protego.parse(text).sitemaps)
    except Exception:  # noqa: BLE001 - a broken robots.txt names no sitemap
        return []


async def read_sitemaps(
    root: str,
    get: Callable[[str], Any],
    parse_robots: Callable[[str], list[str]],
    parse_sitemap: Callable[[bytes, str | None], Any],
    max_sitemaps: int,
    limit: int,
    deadline: float,
) -> dict:
    """robots.txt's Sitemap lines, else /sitemap.xml and /sitemap_index.xml; indexes
    followed breadth-first. `get(url)` → (status, body bytes, content-type)."""
    base = root if root.endswith("/") else root + "/"
    queue: list[str] = []
    try:
        status, body, _ = await get(urljoin(base, "robots.txt"))
        if status < 400:
            queue = parse_robots(body.decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        log.info("sitemap: robots.txt of %s: %s", base, e)
    if not queue:
        queue = [urljoin(base, "sitemap.xml"), urljoin(base, "sitemap_index.xml")]

    seen: set[str] = set()
    urls: dict[str, None] = {}
    read = 0

    async def one(sm: str):
        try:
            status, body, ctype = await get(sm)
            return parse_sitemap(body, ctype) if status < 400 else None
        except Exception as e:  # noqa: BLE001
            log.info("sitemap: %s: %s", sm, e)
            return None

    while queue and read < max_sitemaps and len(urls) < limit and time.monotonic() < deadline:
        batch: list[str] = []
        while queue and len(batch) < min(SITEMAP_CONCURRENCY, max_sitemaps - read):
            sm = queue.pop(0)
            if sm not in seen:
                seen.add(sm)
                batch.append(sm)
        if not batch:
            continue
        remaining = deadline - time.monotonic()
        try:
            results = await asyncio.wait_for(asyncio.gather(*(one(sm) for sm in batch)), timeout=max(remaining, 0.1))
        except asyncio.TimeoutError:
            queue[:0] = batch
            break
        for r in results:
            if r is None or not (r.urls or r.sitemaps):
                continue
            read += 1
            queue.extend(r.sitemaps)
            for u in r.urls:
                urls.setdefault(u, None)
    truncated = bool([q for q in queue if q not in seen]) or len(urls) > limit
    return {"urls": list(urls)[:limit], "sitemaps_read": read, "truncated": truncated}


@app.post("/sitemap", response_model=SitemapResponse)
async def sitemap(req: SitemapRequest):
    parts = urlsplit(req.url if "://" in req.url else f"https://{req.url}")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise HTTPException(status_code=422, detail="url must be an http(s) site")
    root = f"{parts.scheme}://{parts.netloc}/"
    deadline = time.monotonic() + req.timeout_ms / 1000
    try:
        parse_sitemap = _scrapling_sitemap_parser()
    except ModuleNotFoundError as e:
        raise HTTPException(status_code=500, detail=f"sitemap dependency missing: {e}")
    async with httpx.AsyncClient(
        follow_redirects=True, timeout=min(15.0, req.timeout_ms / 1000), headers={"User-Agent": _RAW_UA}
    ) as client:

        async def get(url: str):
            r = await client.get(url)
            return r.status_code, r.content, r.headers.get("content-type")

        return SitemapResponse(
            **await read_sitemaps(root, get, _protego_sitemaps, parse_sitemap, req.max_sitemaps, req.limit, deadline)
        )


# ── Static pages: /static ────────────────────────────────────────────
#
# The first rung of the toolkit's static-first fetch (fetchPage, `staticFirst`):
# one GET through Scrapling's own AsyncFetcher — curl_cffi with Chrome's TLS and
# HTTP/2 fingerprint and real browser headers — on the direct exit, OFF the
# browser slots like /sitemap. Most small sites are server-rendered; a browser
# render on a residential exit is what they cost before (30-80 s queued behind
# other renders, per-GB proxy) for HTML a plain GET returns in under a second.
# The caller decides whether the answer is usable (toolkit staticUsable) and
# falls back to the browser when it is not; `challenged` is this side's evidence.

STATIC_CONCURRENCY = int(os.environ.get("STATIC_CONCURRENCY", "16"))
_static_slots = asyncio.Semaphore(STATIC_CONCURRENCY)
STATIC_MAX_BYTES = 5_000_000


class StaticRequest(BaseModel):
    url: str = Field(..., description="Page URL (http/https)")
    timeout_ms: int = Field(15_000, ge=1_000, le=60_000, description="Deadline for the GET")


class StaticResponse(BaseModel):
    status: int
    url: str
    html: str
    size: int
    challenged: bool = Field(..., description="The answer is a challenge interstitial (looks_like_challenge)")
    content_type: str | None = None


async def static_get(url: str, timeout_ms: int, get: Callable[..., Any]) -> dict:
    """One impersonated GET → the StaticResponse fields. `get` is AsyncFetcher.get."""
    async with _static_slots:
        r = await asyncio.wait_for(
            # follow_redirects left at Scrapling's "safe": no redirect into a private address
            get(url, timeout=timeout_ms / 1000, stealthy_headers=True, retries=1),
            timeout=timeout_ms / 1000 + 5,
        )
    body = r.body if isinstance(r.body, (bytes, bytearray)) else str(r.body or "").encode()
    ctype = (r.headers or {}).get("content-type") or (r.headers or {}).get("Content-Type")
    if ctype and not re.search(r"html|xml|text", ctype, re.I):
        html = ""  # a PDF or an image is not a page to read
    else:
        html = body[:STATIC_MAX_BYTES].decode(getattr(r, "encoding", None) or "utf-8", "replace")
    return {
        "status": int(r.status),
        "url": str(r.url),
        "html": html,
        "size": len(body),
        "challenged": looks_like_challenge(int(r.status), html),
        "content_type": ctype,
    }


@app.post("/static", response_model=StaticResponse)
async def static_endpoint(req: StaticRequest):
    if urlsplit(req.url).scheme not in ("http", "https"):
        raise HTTPException(status_code=422, detail="url must be http(s)")
    from scrapling.fetchers import AsyncFetcher

    try:
        return StaticResponse(**await static_get(req.url, req.timeout_ms, AsyncFetcher.get))
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail=f"[static] no answer within {req.timeout_ms} ms")
    except Exception as e:  # noqa: BLE001 - DNS, refused, TLS: the caller falls back or reports
        raise HTTPException(status_code=502, detail=f"[static] {redact(str(e))[:500]}")


# ── Capture through page_action: screenshot / pdf / eval ────────────
#
# No auto-escalation here, unlike /fetch: a challenged page should be ROUTED
# (Italian and managed-challenge hosts go to Camoufox) rather than solved, and
# a screenshot of a challenge page is a truthful answer to the wrong question.


class ActionFailed(Exception):
    """The page_action failed while the driver itself is fine.

    Raised by _do_action after the fetch returns, so the session is kept: a
    bad caller script (or a page that cannot evaluate it) is not evidence that
    the browser needs rebuilding.
    """


def _do_action(
    mode: Mode,
    req_url: str,
    timeout_ms: int,
    network_idle: bool,
    wait_ms: int,
    action: Callable[[Any, dict], None],
    page_setup: Callable[[Any], None] | None = None,
) -> dict:
    """Runs inside this mode's single-thread executor: fetch, settle, act."""
    session = _ensure_session_in_worker(mode)
    box: dict[str, Any] = {}

    def wrapper(page: Any) -> None:
        # page_action runs BEFORE Scrapling's own post-action wait, so any
        # settle time must be spent here, before the capture.
        if wait_ms:
            page.wait_for_timeout(wait_ms)
        try:
            action(page, box)
        except Exception as e:  # noqa: BLE001 - reported through the box, not raised
            box["error"] = f"{type(e).__name__}: {e}"

    try:
        page = session.fetch(
            req_url,
            network_idle=network_idle,
            timeout=timeout_ms,
            disable_resources=False,  # a screenshot without CSS is not a screenshot
            page_action=wrapper,
            **({"page_setup": page_setup} if page_setup else {}),
        )
    except Exception:
        _discard_session(mode)
        raise
    if "error" in box:
        raise ActionFailed(box["error"])
    return {"status": page.status, "url": page.url, "mode": mode.value, **box}


async def _run_action(
    req: Any, action: Callable[[Any, dict], None], page_setup: Callable[[Any], None] | None = None
) -> dict:
    mode = req.mode or pick_mode(req.url)
    timeout_ms = req.timeout_ms
    network_idle = getattr(req, "network_idle", False)
    try:
        return await _execute(
            mode,
            timeout_ms,
            partial(
                _do_action, mode, req.url, timeout_ms, network_idle,
                req.wait_ms, action, page_setup,
            ),
        )
    except HTTPException:
        raise
    except ActionFailed as e:
        raise HTTPException(status_code=400, detail=f"[{mode.value}] capture failed: {e}")
    except Exception as e:  # noqa: BLE001
        log.exception("capture failed url=%s mode=%s", req.url, mode.value)
        raise HTTPException(status_code=502, detail=f"[{mode.value}] {e}")


class ScreenshotRequest(BaseModel):
    url: str = Field(..., description="Absolute URL to capture")
    mode: Mode | None = None
    full_page: bool = Field(True, description="Capture the whole scrollable page")
    wait_ms: int = Field(0, ge=0, le=60_000, description="Settle time before capture")
    network_idle: bool = Field(False, description="Wait for network idle before capture")
    timeout_ms: int = Field(60_000, ge=1_000, le=MAX_FETCH_MS)


class PdfRequest(BaseModel):
    url: str = Field(..., description="Absolute URL to print")
    mode: Mode | None = None
    wait_ms: int = Field(0, ge=0, le=60_000, description="Settle time before print")
    timeout_ms: int = Field(60_000, ge=1_000, le=MAX_FETCH_MS)
    format: str = Field("A4", description="Paper format accepted by Chromium print-to-PDF")
    landscape: bool = False
    html: str | None = Field(
        None,
        description="Print this document instead of the live page: the navigation to `url` "
                    "is answered with it (scripts stripped), subresources load as usual. "
                    "How a page rendered by another browser (Camoufox) gets printed.",
    )


class EvalRequest(BaseModel):
    url: str = Field(..., description="Absolute URL to open")
    scripts: list[str] = Field(..., min_length=1, description="JS expressions/IIFEs, evaluated in order")
    mode: Mode | None = None
    wait_ms: int = Field(0, ge=0, le=60_000, description="Settle time before the first script")
    timeout_ms: int = Field(60_000, ge=1_000, le=MAX_FETCH_MS)


class CaptureResponse(BaseModel):
    status: int
    url: str
    mode: str
    b64: str


class EvalResponse(BaseModel):
    status: int
    url: str
    mode: str
    results: list[Any]


@app.post("/screenshot", response_model=CaptureResponse)
async def screenshot_endpoint(req: ScreenshotRequest):
    def act(page: Any, box: dict) -> None:
        box["b64"] = base64.b64encode(
            page.screenshot(full_page=req.full_page, type="png")
        ).decode()

    return CaptureResponse(**await _run_action(req, act))


_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.I | re.S)


def strip_scripts(html: str) -> str:
    """A rendered DOM needs no scripts to print, and re-running them in another
    browser can re-route, re-hydrate or re-challenge the page."""
    return _SCRIPT_RE.sub("", html)


def serve_document(html: str) -> Callable[[Any], None]:
    """page_setup that answers the main-frame navigation with `html`, once."""
    body = strip_scripts(html)

    def setup(page: Any) -> None:
        served = {"done": False}  # per page: Scrapling retries on a fresh one

        def handle(route: Any) -> None:
            r = route.request
            if not served["done"] and r.is_navigation_request() and r.frame == page.main_frame:
                served["done"] = True
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
            else:
                route.fallback()

        page.route("**/*", handle)

    return setup


@app.post("/pdf", response_model=CaptureResponse)
async def pdf_endpoint(req: PdfRequest):
    def act(page: Any, box: dict) -> None:
        box["b64"] = base64.b64encode(
            page.pdf(format=req.format, landscape=req.landscape, print_background=True)
        ).decode()

    setup = serve_document(req.html) if req.html else None
    return CaptureResponse(**await _run_action(req, act, setup))


@app.post("/eval", response_model=EvalResponse)
async def eval_endpoint(req: EvalRequest):
    def act(page: Any, box: dict) -> None:
        results: list[Any] = []
        for script in req.scripts:
            value = page.evaluate(script)
            try:
                json.dumps(value)
            except (TypeError, ValueError):
                # page.evaluate already serialises JSON-able results, but a
                # proxy/handle can slip through — degrade to repr, don't fail
                # the scripts that DID succeed.
                value = repr(value)
            results.append(value)
        box["results"] = results

    return EvalResponse(**await _run_action(req, act))
