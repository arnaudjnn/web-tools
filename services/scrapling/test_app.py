"""Unit tests for the Scrapling sidecar's pure functions.

No browser and no Scrapling install: the two Scrapling imports app.py needs at
module load are stubbed, so this runs with only fastapi + httpx installed:

    python -m unittest discover -s services/scrapling -p 'test_*.py' -v
"""

import asyncio
import sys
import time
import types
import unittest

for name in (
    "scrapling",
    "scrapling.engines",
    "scrapling.engines.toolbelt",
    "scrapling.engines.toolbelt.proxy_rotation",
    "scrapling.fetchers",
):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["scrapling.engines.toolbelt.proxy_rotation"].ProxyRotator = object
sys.modules["scrapling.fetchers"].AsyncStealthySession = object

import app  # noqa: E402


class PickMode(unittest.TestCase):
    def test_stealth_hosts(self):
        self.assertIs(app.pick_mode("https://www.linkedin.com/in/x"), app.Mode.STEALTH)
        self.assertIs(app.pick_mode("https://linkedin.com/"), app.Mode.STEALTH)
        self.assertIs(app.pick_mode("https://web.archive.org/cdx/search/cdx?url=x"), app.Mode.STEALTH)

    def test_suffix_match_is_on_a_label_boundary(self):
        self.assertIs(app.pick_mode("https://notlinkedin.com/"), app.Mode.FAST)

    def test_default_is_fast(self):
        self.assertIs(app.pick_mode("https://example.com/"), app.Mode.FAST)
        self.assertIs(app.pick_mode("not a url"), app.Mode.FAST)

    def test_trustpilot_is_never_solve(self):
        self.assertIs(app.pick_mode("https://www.trustpilot.com/review/x"), app.Mode.FAST)
        self.assertTrue(app._host_matches("www.trustpilot.com", app.NEVER_ESCALATE_HOSTS))


class LooksLikeChallenge(unittest.TestCase):
    def test_interstitial(self):
        self.assertTrue(app.looks_like_challenge(403, "<title>Just a moment...</title>"))
        self.assertTrue(app.looks_like_challenge(503, "window._cf_chl_opt={}"))

    def test_status_must_be_a_challenge_status(self):
        self.assertFalse(app.looks_like_challenge(200, "<title>Just a moment...</title>"))
        self.assertFalse(app.looks_like_challenge(404, "<title>Just a moment...</title>"))

    def test_plain_forbidden_is_not_a_challenge(self):
        self.assertFalse(app.looks_like_challenge(403, "<h1>Forbidden</h1>"))

    def test_large_pages_are_real_pages(self):
        self.assertFalse(app.looks_like_challenge(403, "just a moment" + "x" * 200_001))


class AbsolutizeLinks(unittest.TestCase):
    def test_relative_links_and_images(self):
        md = "[a](/users/1) ![i](img.png) [b](../up)"
        self.assertEqual(
            app._absolutize_links(md, "https://ex.com/dir/page"),
            "[a](https://ex.com/users/1) ![i](https://ex.com/dir/img.png) [b](https://ex.com/up)",
        )

    def test_schemed_targets_untouched(self):
        md = "[m](mailto:a@b.c) [h](https://x.org/p) [d](data:image/png;base64,AA)"
        self.assertEqual(app._absolutize_links(md, "https://ex.com/"), md)

    def test_title_is_kept(self):
        self.assertEqual(
            app._absolutize_links('[a](/p "Title")', "https://ex.com/"),
            '[a](https://ex.com/p "Title")',
        )


class Deadlines(unittest.TestCase):
    def test_caps_are_validated_not_clamped(self):
        with self.assertRaises(Exception):
            app.FetchRequest(url="https://ex.com", timeout_ms=app.MAX_FETCH_MS + 1)
        for model in (app.RawRequest, app.ScreenshotRequest, app.PdfRequest):
            with self.assertRaises(Exception):
                model(url="https://ex.com", timeout_ms=180_000)
        self.assertEqual(app.FetchRequest(url="https://ex.com", timeout_ms=app.MAX_FETCH_MS).timeout_ms, 90_000)

    def test_slack_stays_under_the_client_abort(self):
        # The toolkit aborts at timeout + 25s (scrapling.ts CLIENT_SLACK_MS).
        self.assertLess(app.HARD_DEADLINE_SLACK_S, 25)

    def test_escalation_fits_inside_the_first_deadline(self):
        now = time.monotonic()
        deadline = now + 60 + app.HARD_DEADLINE_SLACK_S
        budget = app.escalation_budget_ms(deadline, now + 30)  # first run took 30s
        self.assertGreater(budget, 0)
        # Second run's timeout plus half the slack still lands on the same deadline.
        self.assertLessEqual(now + 30 + budget / 1000 + app.HARD_DEADLINE_SLACK_S / 2, deadline + 1e-6)

    def test_no_escalation_when_the_budget_is_spent(self):
        now = time.monotonic()
        deadline = now + 60 + app.HARD_DEADLINE_SLACK_S
        self.assertEqual(app.escalation_budget_ms(deadline, deadline - 5), 0)

    def test_an_unsolvable_challenge_cannot_spend_the_whole_request(self):
        now = time.monotonic()
        self.assertEqual(app.escalation_budget_ms(now + 110, now), app.MAX_ESCALATION_MS)

    def test_a_run_that_starts_has_its_whole_timeout(self):
        self.assertLess(app.QUEUE_WAIT_S, app.HARD_DEADLINE_SLACK_S)


class Endpoints(unittest.IsolatedAsyncioTestCase):
    """The HTTP contract over the pool, with a fake session behind it."""

    def use(self, fetch, mode=None, tabs=(), **pool):
        ready = list(tabs)

        class Session:
            calls = []
            page_pool = types.SimpleNamespace(
                get_ready_page=lambda: ready[0] if ready else None, remove_page=ready.remove)

            async def start(self):
                pass

            async def close(self):
                pass

            async def fetch(self, url, **kw):
                self.calls.append((url, kw))
                return await fetch(len(self.calls), url, kw)

        app.BrowserPool._launch_lock = asyncio.Lock()
        mode = mode or app.Mode.FAST
        before = app._pools[mode]
        app._pools[mode] = app.BrowserPool(mode.value, Session, **{"slots": 1, "queue_s": 0.05, "cancel_grace_s": 0.05, **pool})
        self.addCleanup(app._pools.__setitem__, mode, before)
        return Session.calls

    @staticmethod
    def page(url="https://ex.com/", status=200, html="<p>ok</p>"):
        return types.SimpleNamespace(status=status, url=url, html_content=html)

    async def test_no_tab_is_left_for_the_next_caller(self):
        closed = []

        def tab(name, error=None):
            async def close():
                closed.append(name)
                if error:
                    raise error
            return types.SimpleNamespace(page=types.SimpleNamespace(close=close))

        async def fetch(n, url, kw):
            if url.endswith("/dead"):
                raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")
            return self.page(url)

        self.use(fetch, tabs=[tab("a", RuntimeError("browser gone")), tab("b")])
        self.assertEqual((await app.fetch(app.FetchRequest(url="https://ex.com/"))).status, 200)
        self.assertEqual(closed, ["a", "b"])
        self.use(fetch, tabs=[tab("c")])
        with self.assertRaises(app.HTTPException):
            await app.fetch(app.FetchRequest(url="https://ex.com/dead"))
        self.assertEqual(closed, ["a", "b", "c"])

    async def test_fetch(self):
        async def fetch(n, url, kw):
            return self.page(url)

        calls = self.use(fetch)
        r = await app.fetch(app.FetchRequest(url="https://ex.com/", wait_ms=5))
        self.assertEqual((r.status, r.mode, r.escalated, r.size), (200, "fast", False, 9))
        self.assertEqual(calls[0][1]["wait"], 5)
        self.assertTrue(calls[0][1]["disable_resources"])

    async def test_a_dropped_connection_is_retried_once_a_timeout_is_not(self):
        async def reset_then_ok(n, url, kw):
            if n == 1:
                raise RuntimeError("Page.goto: net::ERR_CONNECTION_RESET at https://ex.com/")
            return self.page(url)

        calls = self.use(reset_then_ok)
        self.assertEqual((await app.fetch(app.FetchRequest(url="https://ex.com/"))).status, 200)
        self.assertEqual(len(calls), 2)

        async def slow(n, url, kw):
            raise RuntimeError("Page.goto: Timeout 1000ms exceeded.")

        calls = self.use(slow)
        with self.assertRaises(app.HTTPException) as e:
            await app.fetch(app.FetchRequest(url="https://ex.com/"))
        self.assertEqual((e.exception.status_code, len(calls)), (502, 1))

    async def test_full_slots_answer_503_and_healthz_shows_the_age(self):
        gate = asyncio.Event()

        async def hold(n, url, kw):
            await gate.wait()
            return self.page(url)

        self.use(hold)
        first = asyncio.create_task(app.fetch(app.FetchRequest(url="https://ex.com/")))
        await asyncio.sleep(0.01)
        self.assertEqual(app.healthz()["busy_age_s"], {"fast": [0]})
        with self.assertRaises(app.HTTPException) as e:
            await app.fetch(app.FetchRequest(url="https://ex.com/2"))
        self.assertEqual(e.exception.status_code, 503)
        gate.set()
        await first
        self.assertEqual(app.healthz()["busy_age_s"], {})

    async def test_an_unsolved_challenge_returns_the_original_answer(self):
        async def wall(n, url, kw):
            return self.page(url, 403, "<title>Just a moment...</title>")

        async def forever(n, url, kw):
            await asyncio.sleep(60)

        self.use(wall)
        self.use(forever, app.Mode.SOLVE)
        budget, app.MAX_ESCALATION_MS = app.MAX_ESCALATION_MS, 50
        self.addCleanup(setattr, app, "MAX_ESCALATION_MS", budget)
        r = await app.fetch(app.FetchRequest(url="https://ex.com/"))
        self.assertEqual((r.status, r.escalated), (403, False))
        self.assertEqual(app.healthz()["busy_age_s"], {})  # the solver is not left running

    async def test_a_site_just_not_solved_is_not_tried_again_for_a_while(self):
        solves = []

        async def wall(n, url, kw):
            return self.page(url, 403, "<title>Just a moment...</title>")

        async def solver(n, url, kw):
            solves.append(url)
            if "later" in url:
                return self.page(url, 200, "<p>welcome</p>")
            raise RuntimeError("No Cloudflare challenge found.")

        self.use(wall)
        self.use(solver, app.Mode.SOLVE)
        self.addCleanup(app._unsolved.clear)
        for path in ("a", "b"):
            r = await app.fetch(app.FetchRequest(url=f"https://wall.test/{path}"))
            self.assertEqual((r.status, r.escalated), (403, False))
        await app.fetch(app.FetchRequest(url="https://other.test/"))
        self.assertEqual(solves, ["https://wall.test/a", "https://other.test/"])
        app._unsolved["wall.test"] = 0  # its time is up
        r = await app.fetch(app.FetchRequest(url="https://wall.test/later"))
        self.assertEqual((r.status, r.escalated), (200, True))
        self.assertNotIn("wall.test", app._unsolved)

    async def test_a_script_that_throws_is_the_callers_400(self):
        class Page:
            async def evaluate(self, script):
                if script == "nope()":
                    raise ReferenceError("nope is not defined")
                return 2

        async def fetch(n, url, kw):
            await kw["page_action"](Page())
            return self.page(url)

        self.use(fetch)
        ok = await app.eval_endpoint(app.EvalRequest(url="https://ex.com/", scripts=["1+1"]))
        self.assertEqual(ok.results, [2])
        with self.assertRaises(app.HTTPException) as e:
            await app.eval_endpoint(app.EvalRequest(url="https://ex.com/", scripts=["nope()"]))
        self.assertEqual(e.exception.status_code, 400)


class ServeDocument(unittest.TestCase):
    def test_strip_scripts(self):
        html = '<p>a</p><script src="x.js"></script><SCRIPT>evil()</SCRIPT ><p>b</p>'
        self.assertEqual(app.strip_scripts(html), "<p>a</p><p>b</p>")

    def test_main_frame_navigation_is_answered_once(self):
        main = object()

        class Req:
            def __init__(self, nav, frame):
                self._nav, self.frame = nav, frame

            def is_navigation_request(self):
                return self._nav

        class Route:
            def __init__(self, req):
                self.request, self.fulfilled, self.fell_back = req, None, False

            async def fulfill(self, **kw):
                self.fulfilled = kw

            async def fallback(self):
                self.fell_back = True

        class Page:
            main_frame = main

            async def route(self, pattern, handler):
                self.pattern, self.handler = pattern, handler

        page = Page()
        first, again, sub = Route(Req(True, main)), Route(Req(True, main)), Route(Req(False, main))

        async def go():
            await app.serve_document("<p>ok</p><script>x()</script>")(page)
            for r in (first, again, sub):
                await page.handler(r)

        asyncio.run(go())
        self.assertEqual(first.fulfilled["body"], "<p>ok</p>")
        self.assertTrue(again.fell_back)
        self.assertTrue(sub.fell_back)


class RedactTest(unittest.TestCase):
    """Proxy credentials never reach a log line (2026-10-21: the scrapling
    library logged its failing proxy config, password included)."""

    def test_masks_password_field_and_url_credentials(self):
        from app import redact
        line = "Proxy '{'server': 'http://p.example:1000', 'username': 'u1', 'password': 's3cret_country-US'}' failed"
        self.assertNotIn("s3cret", redact(line))
        self.assertIn("'password': '***'", redact(line))
        self.assertEqual(redact("via http://u1:s3cret@p.example:1000/"), "via http://u1:***@p.example:1000/")


class ReadSitemaps(unittest.TestCase):
    """web_map's sitemap half, with the fetch and Scrapling's parsers faked."""

    class R:
        def __init__(self, urls=(), sitemaps=()):
            self.urls, self.sitemaps = list(urls), list(sitemaps)

    def run_read(self, pages, robots=None, max_sitemaps=10, limit=5000, deadline_s=30):
        asked = []

        async def get(url):
            asked.append(url)
            if url.endswith("/robots.txt"):
                return (200, (robots or "").encode(), "text/plain") if robots is not None else (404, b"", None)
            return (200, url.encode(), "application/xml") if url in pages else (404, b"", None)

        def parse(body, ctype):
            return pages[body.decode()]

        def robots_parse(text):
            return [l.split(":", 1)[1].strip() for l in text.splitlines() if l.lower().startswith("sitemap:")]

        out = asyncio.run(app.read_sitemaps("https://a.it", get, robots_parse, parse, max_sitemaps, limit, time.monotonic() + deadline_s))
        return out, asked

    def test_robots_index_and_children(self):
        out, asked = self.run_read(
            {
                "https://a.it/idx.xml": self.R(sitemaps=["https://a.it/p.xml", "https://a.it/q.xml.gz"]),
                "https://a.it/p.xml": self.R(urls=["https://a.it/", "https://a.it/contatti"]),
                "https://a.it/q.xml.gz": self.R(urls=["https://a.it/contatti", "https://a.it/privacy"]),
            },
            robots="User-agent: *\nSitemap: https://a.it/idx.xml",
        )
        self.assertEqual(out, {"urls": ["https://a.it/", "https://a.it/contatti", "https://a.it/privacy"], "sitemaps_read": 3, "truncated": False})
        self.assertEqual(asked[0], "https://a.it/robots.txt")

    def test_default_locations_without_robots(self):
        out, asked = self.run_read({"https://a.it/sitemap_index.xml": self.R(urls=["https://a.it/x"])})
        self.assertEqual(out["urls"], ["https://a.it/x"])
        self.assertEqual(asked[1:], ["https://a.it/sitemap.xml", "https://a.it/sitemap_index.xml"])

    def test_caps_report_truncated(self):
        pages = {"https://a.it/idx.xml": self.R(sitemaps=[f"https://a.it/s{i}.xml" for i in range(8)])}
        pages.update({f"https://a.it/s{i}.xml": self.R(urls=[f"https://a.it/p{i}"]) for i in range(8)})
        out, _ = self.run_read(pages, robots="Sitemap: https://a.it/idx.xml", max_sitemaps=3)
        self.assertEqual(out["sitemaps_read"], 3)
        self.assertTrue(out["truncated"])
        out, _ = self.run_read(pages, robots="Sitemap: https://a.it/idx.xml", limit=2)
        self.assertEqual(len(out["urls"]), 2)

    def test_an_empty_or_broken_sitemap_is_not_counted(self):
        out, _ = self.run_read({"https://a.it/sitemap.xml": self.R()})
        self.assertEqual(out, {"urls": [], "sitemaps_read": 0, "truncated": False})


class StaticGet(unittest.TestCase):
    """/static's one GET, with Scrapling's AsyncFetcher.get faked."""

    class R:
        def __init__(self, status=200, body=b"<html><body>Ciao</body></html>", headers=None, url="https://a.it/"):
            self.status, self.body, self.url = status, body, url
            self.headers = {"content-type": "text/html; charset=utf-8"} if headers is None else headers
            self.encoding = "utf-8"

    def run_get(self, r):
        asked = {}

        async def get(url, **kw):
            asked.update(kw, url=url)
            return r

        return asyncio.run(app.static_get("https://a.it/", 15_000, get)), asked

    def test_page(self):
        out, asked = self.run_get(self.R())
        self.assertEqual(out["status"], 200)
        self.assertIn("Ciao", out["html"])
        self.assertFalse(out["challenged"])
        self.assertEqual(asked["timeout"], 15)
        self.assertFalse(asked["verify"])  # as the browser sessions: a bad certificate is still a page
        self.assertNotIn("follow_redirects", asked)  # Scrapling's "safe" default
        self.assertNotIn("proxy", asked)

    def test_the_request_names_its_exit(self):
        self.assertEqual(app.StaticRequest(url="https://a.it/").mode, "fast")
        self.assertEqual(app.StaticRequest(url="https://a.it/", mode="stealth").mode, "stealth")

    def test_stealth_takes_the_proxy_with_a_new_session_each_time(self):
        self.addCleanup(setattr, app, "PROXY_URL", app.PROXY_URL)
        app.PROXY_URL = "http://me:pw_{session}@gate.test:1000"
        one, two = app._static_proxy("stealth"), app._static_proxy("stealth")
        self.assertEqual((one["proxy"], one["proxy_auth"][0]), ("http://gate.test:1000", "me"))
        self.assertNotEqual(one["proxy_auth"][1], two["proxy_auth"][1])
        app.PROXY_URL = "http://10.0.0.5:8101"
        self.assertEqual(app._static_proxy("stealth"), {"proxy": "http://10.0.0.5:8101"})
        app.PROXY_URL = ""
        with self.assertRaisesRegex(RuntimeError, "PROXY_URL"):
            app._static_proxy("stealth")

    def test_challenge_is_reported(self):
        out, _ = self.run_get(self.R(status=403, body=b"<title>Just a moment...</title>"))
        self.assertTrue(out["challenged"])

    def test_not_a_page(self):
        out, _ = self.run_get(self.R(body=b"%PDF-1.7", headers={"content-type": "application/pdf"}))
        self.assertEqual(out["html"], "")
        self.assertEqual(out["size"], 8)


if __name__ == "__main__":
    unittest.main()
