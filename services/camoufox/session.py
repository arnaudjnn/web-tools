"""Named, stateful browser sessions: `/session`.

Every other Camoufox endpoint is one call, one page: `/render` and `/eval` open
a page and close it, `/form-submit` runs one form, `/spa-fetch` keeps ONE warmed
page for the whole service (tributario's Akamai flow). None of them can hold a
login whose steps are separated by the CALLER's own wait — a SPID login is
"open, click, fill, submit", then ~30 s for an SMS code that only the caller can
read, then "fill, confirm", then thousands of same-origin fetches in that page.

A session is one browser context + one page on a STICKY residential exit (the
login, the code and the fetches must come from one IP), kept alive between
calls under a caller-chosen name. Each call runs a list of steps in order and
returns one result per step. Sessions live in this replica's memory: Tools pins
a session name to one replica (hash affinity), and a redeploy, an idle TTL or an
eviction ends it — the caller sees `no_session` and logs in again.

Isolation: sessions get their OWN Camoufox browser on their OWN thread, so a
long session neither queues behind renders nor disturbs the warmed spa page.
"""
from __future__ import annotations

import base64
import glob
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

import exits

log = logging.getLogger("camoufox.session")

IDLE_S = int(os.environ.get("SESSION_IDLE_S", "1800"))
MAX_SESSIONS = int(os.environ.get("SESSION_MAX", "8"))
# A recorded session hands its webm back on close, base64 in the JSON: past this
# size it answers video_error instead (a long session at 1152x800 is ~1 MB/min).
VIDEO_MAX_BYTES = int(os.environ.get("SESSION_VIDEO_MAX_BYTES", str(40 * 1024 * 1024)))
VIDEO_SIZE = {"width": 1152, "height": 800}
_DEAD = re.compile(r"has been closed|Target closed|Browser closed|Connection closed|cannot switch to a different thread", re.I)
# Of those, the ones where Playwright itself is gone: nothing of it can be closed any more.
_DRIVER_GONE = re.compile(r"Connection closed|cannot switch to a different thread", re.I)

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="camoufox-session")
# One browser per exit country (None = the pool default). A context's own proxy
# is not what decides the exit: measured 2026-12-22, a context given a US proxy
# (even through a local relay) still left from the browser's Italian launch
# proxy. So a country gets a browser launched on that country, which also makes
# its geoip fingerprint (timezone, locale) match the exit.
# They all run on ONE Playwright: a second one cannot start on the same thread,
# nor can any after one was stopped there ("Sync API inside the asyncio loop").
_playwright = None
_browsers: dict = {}  # country -> browser
_sessions: dict[str, dict[str, Any]] = {}
_turns: dict[str, int] = {}  # session name -> times a caller closed it (which URL of its exit)


def _close_session(name: str, want_video: bool = False) -> Optional[dict]:
    """Close one session. A recorded session's video is only written once its
    context closes, so it is read here: returned when asked for, then deleted."""
    s = _sessions.pop(name, None)
    if not s:
        return None
    video = None
    try:
        s["ctx"].close()
    except Exception:
        pass
    vdir = s.get("video_dir")
    if vdir:
        if want_video:
            video = _read_video(s["page"], vdir)
        shutil.rmtree(vdir, ignore_errors=True)
    log.info("session %s closed", name)
    return video


def _ffmpeg_present() -> bool:
    root = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.expanduser("~/.cache/ms-playwright")
    return bool(glob.glob(os.path.join(root, "ffmpeg-*", "ffmpeg-*")))


def _read_video(page, vdir: str) -> dict:
    try:
        path = page.video.path() if page.video else None
    except Exception:
        path = None
    if not path or not os.path.exists(path):
        found = [os.path.join(vdir, f) for f in os.listdir(vdir) if f.endswith(".webm")] if os.path.isdir(vdir) else []
        path = found[0] if found else None
    if not path:
        return {"error": "no video was written"}
    size = os.path.getsize(path)
    if size > VIDEO_MAX_BYTES:
        return {"error": f"video is {size} bytes, over SESSION_VIDEO_MAX_BYTES ({VIDEO_MAX_BYTES})", "bytes": size}
    with open(path, "rb") as f:
        return {"mime": "video/webm", "bytes": size, "base64": base64.b64encode(f.read()).decode("ascii")}


def _start_over() -> None:
    """A new thread, with nothing open. The old thread closes what it held, and nobody
    waits for it: closing through a dead driver never returns (seen 2026-12-24), and a
    second Playwright cannot start on a thread that had one."""
    global _executor, _playwright, _browsers, _sessions
    old, held = _executor, (_sessions, _browsers, _playwright)
    _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="camoufox-session")
    _sessions, _browsers, _playwright = {}, {}, None
    old.submit(_dispose, *held)
    old.shutdown(wait=False)


def _dispose(sessions: dict, browsers: dict, playwright) -> None:
    for s in sessions.values():
        if s.get("video_dir"):
            shutil.rmtree(s["video_dir"], ignore_errors=True)
    for close in [b.close for b in browsers.values()] + ([playwright.stop] if playwright else []):
        try:
            close()
        except Exception:
            pass


def _alive(country) -> bool:
    """Whether this country's browser still answers its driver. Read after a failed call:
    the flag moves on an event, which Playwright delivers while a call is running."""
    try:
        return bool(_browsers[country].is_connected())
    except Exception:
        return False


def _drop_country_browser(country) -> None:
    """Close one browser, and forget the sessions that lived in it. The others stay."""
    for n in [n for n, s in _sessions.items() if s.get("country") == country]:
        _close_session(n)
    browser = _browsers.pop(country, None)
    if browser is not None:
        try:
            browser.close()
        except Exception:
            pass


def _browser_died(country, name: str, error: Exception) -> None:
    lived = [n for n, s in _sessions.items() if s.get("country") == country and n != name]
    log.warning("the session browser (%s) died under %s, with sessions %s: %s", country or "default exit", name,
                lived, " ".join(str(error).split())[-700:])
    _drop_country_browser(country)


def _reap(now: float) -> None:
    for n, s in list(_sessions.items()):
        if now - s["last_used"] > IDLE_S:
            log.info("session %s idle %.0fs — closing", n, now - s["last_used"])
            _close_session(n)


def _start_playwright():
    from playwright.sync_api import sync_playwright
    return sync_playwright().start()


def _launch(playwright, proxy):
    from camoufox.sync_api import NewBrowser
    return NewBrowser(playwright, headless=True, geoip=True, humanize=True, proxy=proxy)


def _ensure_browser(proxy, country=None):
    """The browser for `country` (None: the pool default), launched through the
    FIRST such session's own proxy: the launch's geoip lookup goes through it, so
    a launch does not depend on another exit being up. Every context then sets its own proxy.
    A country browser with no session left is closed, to keep memory flat."""
    for other in [c for c in _browsers if c is not None and c != country]:
        if not any(s.get("country") == other for s in _sessions.values()):
            log.info("no %s session left: closing that browser", other)
            _drop_country_browser(other)
    if country in _browsers:
        if _alive(country):
            return _browsers[country]
        log.warning("the session browser (%s) had died: replacing it", country or "default exit")
        _drop_country_browser(country)
    if proxy is None:
        raise RuntimeError("PROXY_URL must be set as http://user:pass@host:port")
    global _playwright
    if _playwright is None:
        _playwright = _start_playwright()
    browser = _launch(_playwright, proxy)
    _browsers[country] = browser
    log.info("session browser ready (%s)", country or "default exit")
    return browser


def _visible_buttons(page) -> list[str]:
    return page.evaluate("""() => {
      const out = []
      document.querySelectorAll("button, input[type=submit], input[type=button], a, [role=button]").forEach((n) => {
        const t = ((n.textContent || n.value || "").trim()).replace(/\\s+/g, " ").slice(0, 60)
        if (t && n.offsetParent !== null) out.push(`${n.tagName}:${t}`)
      })
      return out.slice(0, 40)
    }""")


def _click(page, step: dict) -> str:
    timeout = int(step.get("timeout_ms") or 5000)
    if step.get("selector"):
        page.locator(step["selector"]).first.click(timeout=timeout)
        return step["selector"]
    name = step.get("name")
    if not name:
        raise ValueError("click needs selector or name")
    rx = re.compile(name, re.I)
    roles = [step["role"]] if step.get("role") else ["button", "link"]
    for role in roles:
        loc = page.get_by_role(role, name=rx).first
        try:
            if loc.is_visible(timeout=1500):
                loc.click(timeout=timeout)
                return f"{role}:{name}"
        except Exception:
            continue
    raise LookupError(f"no visible {'/'.join(roles)} named /{name}/")


def _locate_input(page, step: dict):
    if step.get("selector"):
        return page.locator(step["selector"]).first
    if step.get("placeholder"):
        return page.get_by_placeholder(re.compile(step["placeholder"], re.I)).first
    if step.get("label"):
        return page.get_by_label(re.compile(step["label"], re.I)).first
    raise ValueError("needs selector, placeholder or label")


_PAGE_ONLY = {"goto", "wait", "wait_url", "press", "screenshot", "frames"}


def _list_frames(page) -> list[dict]:
    """Every child frame with what identifies it: its URL, name, and the iframe
    element's id/title (chat widgets are usually found by one of these)."""
    out = []
    for fr in page.frames:
        if fr == page.main_frame:
            continue
        info = {"url": fr.url, "name": fr.name}
        try:
            el = fr.frame_element()
            info.update(el.evaluate("e => ({id: e.id || null, title: e.title || null, visible: !!(e.offsetWidth || e.offsetHeight)})"))
        except Exception:
            pass
        out.append(info)
    return out[:60]


def _target(page, step: dict, timeout_ms: int):
    """The page, or the frame a step names. `frame` is a regex on a frame's URL or
    name; `frame_selector` is CSS for the iframe element. Both resolve to a
    Playwright Frame, which works the same for cross-origin iframes (a chat
    widget served from its vendor's domain) and exposes the locator, role and
    evaluate methods the step helpers use. Waits for the frame to appear."""
    fsel, frx = step.get("frame_selector"), step.get("frame")
    if not fsel and not frx:
        return page
    if step["action"] in _PAGE_ONLY:
        raise ValueError(f"{step['action']} runs on the page, not in a frame")
    if fsel:
        handle = page.locator(fsel).first.element_handle(timeout=timeout_ms)
        fr = handle.content_frame() if handle else None
        if fr is None:
            raise LookupError(f"{fsel} is not an iframe")
        return fr
    rx = re.compile(frx, re.I)
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for fr in page.frames:
            if fr != page.main_frame and (rx.search(fr.url or "") or rx.search(fr.name or "")):
                return fr
        if time.monotonic() >= deadline:
            raise LookupError(f"no frame matching /{frx}/")
        page.wait_for_timeout(250)


def _run_step(page, step: dict) -> Any:
    a = step["action"]
    t = int(step.get("timeout_ms") or 30_000)
    if a == "frames":
        return _list_frames(page)
    root = page
    page = _target(page, step, t)
    if a == "goto":
        r = page.goto(step["url"], wait_until=step.get("wait_until") or "domcontentloaded", timeout=t)
        return {"status": r.status if r else None, "url": page.url}
    if a == "wait":
        root.wait_for_timeout(int(step.get("ms") or 1000))
        return None
    if a == "wait_url":
        rx = re.compile(step["pattern"])
        page.wait_for_url(lambda u: bool(rx.search(u)), timeout=t)
        return page.url
    if a == "wait_selector":
        page.locator(step["selector"]).first.wait_for(state=step.get("state") or "visible", timeout=t)
        return True
    if a == "click":
        return _click(page, step)
    if a == "fill":
        _locate_input(page, step).fill(str(step.get("value") or ""), timeout=t)
        return True
    if a == "type":
        loc = _locate_input(page, step)
        loc.click(timeout=t)
        loc.press_sequentially(str(step.get("value") or ""), delay=int(step.get("delay_ms") or 60))
        return True
    if a == "press":
        root.keyboard.press(step["key"])
        return True
    if a == "eval":
        return page.evaluate(step["js"], step.get("arg"))
    if a == "url":
        return page.url
    if a == "text":
        txt = page.evaluate("() => document.body ? document.body.innerText : ''")
        return txt[: int(step.get("max_chars") or 4000)]
    if a == "buttons":
        return _visible_buttons(page)
    if a == "screenshot":
        return base64.b64encode(root.screenshot(full_page=bool(step.get("full_page")))).decode("ascii")
    raise ValueError(f"unknown action {a!r}")


def _on_thread(executor, *args) -> dict:
    if executor is not _executor:  # queued on a thread that was replaced meanwhile
        raise RuntimeError("cannot switch to a different thread")
    return _do_session(*args)


def _open_page(browser, options: dict):
    ctx = browser.new_context(**options)
    return ctx, ctx.new_page()


def _do_session(req: dict, proxy_url, new_token, session_id) -> dict:
    now = time.monotonic()
    _reap(now)
    name = req["session"]
    if req.get("close"):
        if name in _sessions:  # opened again under this name, it takes the exit's next URL
            _turns[name] = _turns.get(name, 0) + 1
        video = _close_session(name, want_video=bool(req.get("return_video")))
        out = {"session": name, "closed": True, "results": [], "url": None, "created": False}
        if video is not None:
            out["video"] = video
        return out
    s = _sessions.get(name)
    created = False
    if s is None:
        if not req.get("create", True):
            return {"session": name, "error": "no_session", "results": [], "url": None, "created": False}
        if req.get("record") and not _ffmpeg_present():
            # Fail fast: without Playwright's ffmpeg, recording hangs the driver.
            return {"session": name, "error": "recording_unavailable: Playwright ffmpeg is not installed",
                    "results": [], "url": None, "created": False}
        exit_token = session_id(req.get("exit_session") or new_token())
        via = req.get("proxy") or exits.DEFAULT
        refuse = lambda error, **more: {"session": name, "error": error, "results": [], "url": None, "created": False, **more}
        urls = exits.names(proxy_url).get(via)
        if not urls:
            return refuse(f"unknown_exit: no exit named {via!r} is configured")
        url = urls[_turns.get(name, 0) % len(urls)]
        try:
            country = exits.normalize(req.get("country"))
        except ValueError as e:
            return refuse(f"bad_country: {e}")
        if country and not exits.takes_country(url):
            return refuse(f"bad_country: exit {via!r} has a fixed country (no {{country}} in its URL)")
        # The browser launches through the first session's own exit (its geoip lookup
        # goes there); every context then sets its own.
        launch_proxy = ctx_proxy = exits.proxy(url, exit_token, country)
        if ctx_proxy is None:
            return refuse(f"bad_exit: the URL of exit {via!r} is not a proxy URL")
        try:
            exits.check(ctx_proxy)
        except exits.Unavailable as e:
            log.warning("session %s: exit %s unavailable: %s", name, via, e)
            return refuse(f"exit_unavailable: {e}", retry_after_s=e.retry_after_s)
        browser = _ensure_browser(launch_proxy, country)
        while len(_sessions) >= MAX_SESSIONS:
            oldest = min(_sessions, key=lambda n: _sessions[n]["last_used"])
            log.info("session cap %d reached — evicting %s", MAX_SESSIONS, oldest)
            _close_session(oldest)
        video_dir = tempfile.mkdtemp(prefix=f"session-{name}-") if req.get("record") else None
        options = dict(
            proxy=ctx_proxy,
            viewport={"width": 1440, "height": 1000},
            ignore_https_errors=bool(req.get("ignore_https_errors")),
            **exits.context_options(country),
            **({"record_video_dir": video_dir, "record_video_size": VIDEO_SIZE} if video_dir else {}),
        )
        try:
            ctx, page = _open_page(browser, options)
        except Exception as e:
            if video_dir:
                shutil.rmtree(video_dir, ignore_errors=True)
            # A browser that died while idle says so only now. No step ran, so opening
            # again on a new one is safe, and the caller never sees it.
            if not _DEAD.search(str(e)) or _DRIVER_GONE.search(str(e)) or _alive(country) or req.get("again"):
                raise
            _browser_died(country, name, e)
            return _do_session({**req, "again": True}, proxy_url, new_token, session_id)
        s = {"ctx": ctx, "page": page, "exit": exit_token, "via": via, "country": country, "created_at": now, "last_used": now,
             "video_dir": video_dir}
        _sessions[name] = s
        created = True
        log.info("session %s opened via %s%s (exit token %s)", name, via, f" in {country}" if country else "", exit_token)
    s["last_used"] = now
    page = s["page"]
    results: list[dict] = []
    error = None
    for i, step in enumerate(req.get("steps") or []):
        try:
            results.append({"action": step["action"], "ok": True, "value": _run_step(page, step)})
        except Exception as e:  # a step failed; the session itself is kept
            msg = str(e).split("\n")[0][:300]
            if _DEAD.search(str(e)):
                # The page is gone: a site can close its own window, or crash. That costs
                # this session; the others only when their browser went with it.
                if _DRIVER_GONE.search(str(e)):
                    log.warning("session driver died under %s, with sessions %s: %s", name, list(_sessions), msg)
                    _start_over()
                elif _alive(s.get("country")):
                    _close_session(name)
                else:
                    _browser_died(s.get("country"), name, e)
                    # Opening the first page is all this session did: do it again.
                    if created and i == 0 and step["action"] == "goto" and not req.get("again"):
                        return _do_session({**req, "again": True}, proxy_url, new_token, session_id)
                results.append({"action": step.get("action"), "ok": False, "error": msg})
                return {"session": name, "error": f"session_lost: step {i} ({step.get('action')}): {msg}",
                        "results": results, "url": None, "created": created}
            results.append({"action": step.get("action"), "ok": False, "error": msg})
            if not step.get("optional"):
                error = f"step {i} ({step.get('action')}) failed: {msg}"
                break
    s["last_used"] = time.monotonic()
    return {"session": name, "created": created, "exit_session": s["exit"], "proxy": s.get("via", exits.DEFAULT),
            "country": s.get("country"),
            "recording": bool(s.get("video_dir")), "url": page.url,
            "results": results, "error": error}


class Step(BaseModel):
    action: Literal["goto", "wait", "wait_url", "wait_selector", "click", "fill", "type",
                    "press", "eval", "url", "text", "buttons", "screenshot", "frames"]
    frame: Optional[str] = Field(None, description="run the step inside the first frame whose URL or name matches this regex (cross-origin iframes included)")
    frame_selector: Optional[str] = Field(None, description="run the step inside the iframe this CSS selector names")
    url: Optional[str] = None
    wait_until: Optional[str] = None
    ms: Optional[int] = Field(None, ge=0, le=120_000)
    pattern: Optional[str] = None
    selector: Optional[str] = None
    state: Optional[str] = None
    name: Optional[str] = None
    role: Optional[str] = None
    placeholder: Optional[str] = None
    label: Optional[str] = None
    value: Optional[str] = None
    delay_ms: Optional[int] = Field(None, ge=0, le=1000)
    key: Optional[str] = None
    js: Optional[str] = None
    arg: Any = None
    max_chars: Optional[int] = Field(None, ge=1, le=200_000)
    full_page: Optional[bool] = None
    timeout_ms: Optional[int] = Field(None, ge=100, le=180_000)
    optional: bool = False

class SessionRequest(BaseModel):
    session: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    steps: list[Step] = Field(default_factory=list, max_length=50)
    create: bool = Field(True, description="open the session when it does not exist; false = answer no_session")
    close: bool = Field(False, description="close the session (steps ignored)")
    return_video: bool = Field(False, description="with close: return the recorded webm as base64 (record must have been set on creation)")
    record: bool = Field(False, description="on creation: record the session's page as a webm video")
    exit_session: Optional[str] = Field(None, description="pin the exit token on creation (same token = same IP)")
    ignore_https_errors: bool = Field(False, description="on creation: accept a chain the browser cannot build (an origin that omits its intermediate)")
    country: Optional[str] = Field(None, pattern=r"^[A-Za-z]{2}$", description="on creation: exit country (ISO 3166-1 alpha-2, e.g. US), for an exit whose URL has {country}; the context's locale, timezone and Accept-Language follow")
    proxy: str = Field(exits.DEFAULT, pattern=exits.NAME, description="on creation: the name of a configured exit (EXITS); default: PROXY_URL")


def register(app, *, proxy_url, new_token, session_id):
    """Mount POST /session and GET /sessions."""
    import asyncio

    from fastapi import HTTPException

    @app.post("/session")
    async def session(req: SessionRequest):
        loop = asyncio.get_running_loop()
        body = req.model_dump()
        body["steps"] = [{k: v for k, v in st.items() if v is not None} for st in body["steps"]]
        for last in (False, True):
            executor = _executor
            try:
                return await loop.run_in_executor(executor, _on_thread, executor, body, proxy_url, new_token, session_id)
            except Exception as e:
                # Playwright itself is gone, and every browser with it. A step that dies is
                # an answer (session_lost), so this was an opening: nothing ran, try again.
                if _DEAD.search(str(e)):
                    log.warning("session driver died (%s) — dropping every session", str(e)[:120])
                    if executor is _executor:  # else another request already started over
                        _start_over()
                    if not last:
                        continue
                else:
                    log.exception("session %s failed", req.session)
                raise HTTPException(status_code=502, detail=str(e)[:300])

    @app.get("/sessions")
    async def sessions():
        now = time.monotonic()
        return {"max": MAX_SESSIONS, "idle_s": IDLE_S, "exits": sorted(exits.names(proxy_url)),
                "sessions": [{"session": n, "via": s.get("via", exits.DEFAULT), "age_s": round(now - s["created_at"]), "idle_s": round(now - s["last_used"])}
                             for n, s in list(_sessions.items())]}
