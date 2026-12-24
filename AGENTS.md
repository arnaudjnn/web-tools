# web-tools — the map

Five Railway services: **Tools** (Next-less Node server: MCP + REST + CLI host),
**Scrapling** sidecar, **Camoufox** sidecar, **SearXNG**, **Redis**, plus the optional **Exits**
(proxy gateway). Forms run
on the one Camoufox (a forms-only role exists but measured no gain, below). Public endpoint
is Tools only; the sidecars are internal. Auth is `Authorization: Bearer <API_KEY>`
(the REST routes read only that header or `?api_key=` — `X-API-Key` does not work).

README is the user-facing story; RAILWAY.md is the template/hosting story. What
lives here is the map, the benchmark that shaped the architecture, and the traps.

## Two fetchers, one router

- `packages/toolkit/src/routing.ts` `pickBackend` decides the backend **by host**;
  callers never choose. `CAMOUFOX_ONLY` (trustpilot, with `forcedWaitMs: 20000`) and
  the deployment's `CAMOUFOX_HOSTS` variable (ours: `.it`; default none) → Camoufox;
  everything else → Scrapling. **A proxy is the last resort for reading a page**:
  on a `CAMOUFOX_HOSTS` host, `web_fetch`, `web_crawl`, `web_map`'s homepage and
  `web_company_site` try Scrapling's direct browser first (`directPage`, mode `fast`,
  no challenge solve) and go to Camoufox on an error, a wall or a shell. Measured
  2026-12-24: 18 of 18 Italian sites, Consob included, answered Railway's own IP, but a
  plain GET lost up to 88% of the words, hence a browser and not `/static`, with a
  2 s settle (`DIRECT_SETTLE_MS`: tecnocasa.it draws its listings after load). `web_html`
  and the captures keep the configured visitor. altalex.com is off the list: the
  default exit refuses its login hosts (CONNECT 409/410), a direct browser reads it.
  Camoufox also
  owns `web_bytes`, `web_eval`, `web_spa_fetch`, forms.
- `functions.ts` `routed()` is the one fallback: preferred sidecar first, the other
  second, the error names both causes. **Every URL tool goes through it** —
  fetch/html/crawl, screenshot, pdf, execute_js. It does **not** fall back on a
  sidecar 4xx (the request itself was refused — replaying a script elsewhere would
  run its side effects twice). PDF is Chromium-only: for a Camoufox host,
  Camoufox renders and Scrapling's `/pdf` prints that DOM (`html` field, the
  navigation is route-fulfilled, scripts stripped). `web_execute_js` on Camoufox
  sequences the scripts into one `/eval` expression.
- **Markdown survives a Scrapling outage**: `markdown.ts` tries `/markdown`, then
  renders locally (turndown + domino, same noise/hidden strip, `<base href>`,
  links absolutised). `web_crawl` results carry `renderer: scrapling|local` —
  assert on it. Wayback GETs fall back from Scrapling `/raw` to Camoufox `/bytes`
  (residential either way; never from the Tools process).
- `sidecar.ts` is the one HTTP client for both sidecars, with a circuit breaker
  that trips **only** on unreachable (ENOTFOUND/ECONNREFUSED/…), 60 s, never on a
  timeout or HTTP error. Both sidecars **spread**: each call goes to the replica
  with the fewest in flight, and one that REFUSES the connection (restarting; nothing
  was sent) is left out for 15 s while the next is asked; only all of them refusing
  trips the breaker. `web_session` and `web_spa_fetch` are pinned instead (their page
  lives in one replica's memory), and `web_recycle` goes to the pinned replicas. It never reuses a socket (`sidecarDispatcher`, keep-alive off): a pooled
  socket a restarted replica had closed failed forms as `UND_ERR_SOCKET`. No retry of a request that may have been sent (forms: a lost
  response may hide a submission). Client aborts: Scrapling timeout+25 s, Camoufox +30 s, forms +60 s.
- One result shape: every tool returns an MCP `ToolResult`; `functionMap` wraps
  each in `instrument()` (counts calls/bytes/errors for **every** tool (incl. `web_form_inspect`, `web_agent`), turns a
  throw into `isError`). JSON-native tools (`output:'data'`: search, snapshots,
  archive, usage_stats) also set `data`, which REST returns bare (500 `{error}` on
  failure) — the v0 contract `health.py` parses. Screenshots are MCP `image`,
  PDFs an embedded `resource`; REST downgrades both to the old base64 text.
- REST validates with the same zod schemas as MCP (`validateParams`): 400
  `{error:'invalid_params', issues}`. SearXNG failures throw (no silent `[]`);
  zero results with `unresponsive_engines` is an error naming them.
- `web_crawl` fetches 4 URLs at a time (answers in order), max 20 URLs, 300 s overall deadline (each fetch's
  timeout shrinks to fit), shaped `{results:[{url,status_code,success,mode,
  renderer,markdown}]}`; a failed or unreached URL is
  `{url,status_code:0,success:false,error}` inside the same array.
- **`formats` and `web_map` follow Firecrawl's names** (`/scrape` formats `links`,
  `emails`, `phoneNumbers`; `/map`), plus `vatNumbers`, which Firecrawl lacks. All
  are fixed rules over the fetched HTML (`extract.ts`, `map.ts`), never an LLM: a VAT
  number carries a checksum, so a pattern is exact where a model invents digits.
  **Use the open-source rule before writing one**: phones are libphonenumber-js
  (`/max` metadata), VAT checksums python-stdnum's port `stdnum`, sitemaps Scrapling's
  `SitemapSpider` methods + protego in the sidecar's `/sitemap`. Ours is only the
  candidate finding (labels, prefixes, block-aware text) and the merge.
  Without `formats`, `web_fetch` answers markdown text exactly as before. Text is
  read with block elements as newlines (no number or address crosses a table cell)
  and inline elements joined; emails are read on a spaced copy too, so a neighbour
  glued to an address ("info@x.itTel") is dropped. Measured 2026-12-23 on 292 Italian
  agency sites: every P.IVA a loose regex found, plus 2. **`/sitemap` does not take
  the mode slot**: sitemaps read through `/raw` queued behind 60 s renders on the same
  slot and web_map timed out (>170 s); direct and concurrent it is 0.4–3.4 s a site.
  **`formats` fetch static first** (`static.ts`, the sidecar's `/static`: Scrapling's
  `AsyncFetcher`, curl_cffi as Chrome, off the slots, 16 at once): the browser renders
  only when the plain GET is an error, a challenge (`looks_like_challenge`) or a shell
  (<400 readable characters), and a host that does not resolve is not retried in one.
  `web_map`'s homepage too. Without `formats` there is no plain GET. Why: agency sites queued
  30–80 s each behind other renders on the one Italian browser and its per-GB exit,
  for HTML a plain GET returns in under a second.
- **`web_company_site` (`company.ts`) answers "which site is this company's" by proof,
  never by resemblance**: a site is the match only when it prints the VAT number asked
  for, not in a maker's credit, on a site printing at most 3 numbers. No `vat`, no
  match. Queries in order, stopping at the first proof: the quoted number on Yahoo (showed
  23 of 35 numbers, 2026-12-24) then on SearXNG (18 of 35), trading name + town on Yahoo,
  name + "partita iva" + number on Yahoo. `engines` replaces them all. Search and fetcher are injected
  (pure to test, like `map.ts`). `SHARED_SITES` (portals, directories, franchise
  networks, social) are never candidates: add a host there when one turns up as a
  false candidate. `web_search` `formats` is Firecrawl's `/search` scrapeOptions.
  Its searches use engine **`yahoo-it`** (`yahoo.ts`): Yahoo through the exits named in
  `SEARCH_EXITS`, in order, each in 3 warm Camoufox sessions, one search per session at a
  time (10/10 in ~1 s on a flat-fee Italian exit, 2026-12-23; 100 firms cost ~0.4 GB on a
  per-GB one). `default` in that list is plain `yahoo`, on Scrapling's stealth exit.

- **A Yahoo search is one plain GET, not a browser** (`fetchYahoo`): `/static` with
  `mode: "stealth"`, curl_cffi as Chrome through PROXY_URL, a new session (so a new
  address) each time; twice, then Scrapling's browser, then Camoufox's. Measured
  2026-12-24: 50/50 searches, 6 at a time, 2.6 s and 65 KB each; "raw HTTP: 500" was a
  client that did not look like Chrome. The address is the limit: a datacenter one is
  refused after ~2 searches, a VPN one after ~9, so put `default` first in `SEARCH_EXITS`
  when it rotates. **Bing answers a datacenter 40/40, with decoys** (the tax office for an
  estate agency's name): count results that are right, never results. Brave refuses at the
  second search.
- `delay` is explicit-only (no hidden 2 s default), 0–60 s. `WebFetchInput.f` is
  `raw|fit` only; `css_selector` implies `fit`. Fetch-shaped `timeout_ms` max is
  90000 = Scrapling `MAX_FETCH_MS` (a vitest asserts they match); above it is a
  400, not a silent cap.

## History: Crawl4AI (removed 2026-09-27)

Removed after a side-by-side benchmark (Scrapling 0.25–1.06 s vs Crawl4AI
2.4–3.8 s on the same URLs, equal markdown once links were absolutised); any
mention of it in code is history. **Trustpilot decided the routing**: Scrapling
fast answers 403/970 B, escalating hit the managed Turnstile and **wedged the
whole worker for minutes**; Camoufox with `wait_ms:20000` renders the full page.

## Scrapling sidecar (`services/scrapling/app.py`)

Endpoints: `/fetch` (with `wait_ms`), `/markdown` (`raw|fit`), `/raw`,
`/screenshot`, `/pdf`, `/eval`, `/healthz`. Traps encoded there:

- **`web.archive.org` drops this project's datacenter egress** (verified
  2026-09-27: wget from the Tools container and `/fetch` fast from the sidecar
  both hang; the same URL answers from a laptop and through the residential
  exit). It sits in `STEALTH_HOSTS`, and `web_archive`/`web_snapshots` call the
  sidecar's `/raw` (plain httpx GET on the mode's egress, no browser) — never
  `fetch` from the server process. Both tools moved into `PROXY_BACKED` in
  `stats.ts` when that landed.
- **Pinned version `scrapling[fetchers]==0.5.4`** (2026-12-24). Markdown is its public
  `Response.markdown()`; ours is only the link absolutising. `/sitemap` still borrows
  `SitemapSpider` methods. `markdownify==1.2.3` is a hard dep of `/markdown`;
  `httpx==0.28.1` of `/raw`. Two 0.5 changes handled in `app.py`: `load_dom` and
  `google_search` are off by default upstream, on here (what LinkedIn was measured with);
  and 0.5 **reuses tabs**, so a fetch saw the last caller's viewport and `window.name`,
  and a cancelled fetch's tab came back as ready: `_close_idle_tabs` closes them.
- **Runs are coroutines, never threads** (`pool.py`, on `AsyncStealthySession`): one
  Chromium per mode, `FAST_SLOTS` 4 / `STEALTH_SLOTS` 3 / `SOLVE_SLOTS` 1 pages at a
  time. The one-thread executors before it could not cancel: a job past its deadline
  kept its slot or its place in the queue. Measured 2026-12-23 over 3 h: 250
  `hard deadline exceeded [fast]`, web_fetch p90 82 s against a 1.7 s median, and one
  Turnstile solve looping 35+ min on the `solve` slot. Same load, real Chromium, 3 dead
  sites then 10 good pages: 0/10 answered before, 10/10 in 0.4 s after. Do not bring
  back a thread around a browser here.
- **One deadline per request** (timeout + 20 s slack; clients abort at +25 s),
  escalation included, and the run is cancelled at it. A slot is waited for 15 s at
  most, then `503 busy` sends the toolkit to Camoufox. An escalation gets what is left,
  30 s at most: Scrapling's solver has no limit of its own.
- **`retries=1` on every session.** Scrapling's default runs a failing page 3 times,
  each with the full timeout. `_fetch_page` retries once, and only a connection dropped
  within 10 s.
- A page error keeps the browser (others are using it). It is retired when it died, when
  a run ignores its cancellation, after 3 overruns in a row or after 500 runs.
- **A launch is bounded (45 s) and a closed browser leaves nothing running** (`procs.py`,
  tini as PID 1). Outage of 2026-12-24, 11:28-14:16 UTC: a browser retired for overruns
  was never closed (its last run was already over, and only a run's end closed it), 145
  threads each. The container ran out (`Target crashed`, then `Resource temporarily
  unavailable`), one launch hung, and it held the lock every pool needs: 100% of `/fetch` answered 504 on both replicas
  until a manual restart. Five browsers in a row that never served a page now end the
  process (`on_broken`), so Railway restarts it; a site that crashes its own page
  (`Page.goto: Page crashed`) never counts.
- **A site whose challenge was just not solved is left alone for 30 min** (`_unsolved`):
  19 of 24 escalations failed that day, ten on one site, 30 s each on the only solve slot.
- `/static` does not verify certificates, like the browser sessions
  (`ignore_https_errors`): small sites with an expired one used to cost a render.
- `timeout_ms` above `MAX_FETCH_MS` (90000) is a 422 on every endpoint, not a
  silent `min()`.
- Action errors return **400** (the page lied; the browser is fine).
- `NEVER_ESCALATE_HOSTS=("trustpilot.com",)` — escalation there cannot win and
  costs the worker. `SOLVE_HOSTS` is empty on purpose; a host only enters it when
  SOLVE is proven to *clear* the challenge, not merely when FAST is refused.

## web_agent (`services/scrapling/agent.py`, `agent_runner.py`)

browser-use (MIT, pinned `0.13.10`) on the Scrapling sidecar, with no new service.
`POST /agent` with `{task, start_url?, max_steps?, allowed_domains?, output_schema?,
timeout_ms?, stealth?, allow_mutations?, allow_form_submit?}` returns
`{final_result, success, steps:[{n, action, url}], urls, duration_s, blocked_requests,
form_submissions, error}`. Traps:

- **It cannot share the sidecar's venv.** browser-use pins `anyio==4.12.1` and
  `markdownify==1.2.2`, while Scrapling 0.5.4 needs `anyio>=4.14` and `/markdown`
  pins 1.2.3. Every release from 0.12.6 to 0.13.10 has the same pins. So it lives
  in `/opt/agent-venv` and runs as a **subprocess**: `agent.py` never imports it,
  and the deadline is a `killpg`, not an unkillable thread. The Dockerfile installs
  the main venv's exact patchright version there, so one Chromium serves both.
- **Disabled without a key**: `503 {disabled:true, reason:"set AGENT_LLM_API_KEY"}`.
  One run per container (flock): a busy replica answers `429 {busy, retryable}`.
  A run needs `start_url` or `allowed_domains`; a run with no domain fence is refused.
- **The agent's browser cannot submit forms.** Patchright launches Chromium and keeps
  a `route("**/*")` guard while browser-use drives it over `cdp_url`. A non-GET
  `document` request (to any host) is aborted, and so is a non-GET xhr/fetch to the
  task's own domains. A site that reads through same-origin POST (GraphQL) needs
  `allow_mutations`. Forms go through `submit_form_via_web_tools`, which is offered
  only with `allow_form_submit` and calls Camoufox `/form-submit` once per run. The
  budget is spent before the call, and only a 503 `retryable` (zero POSTs) refunds it.
  The sidecar needs `CAMOUFOX_FORMS_URL` (else `CAMOUFOX_URL`) for this.
- **The LLM step contract is structured outputs.** Four traps, all measured on
  `claude-sonnet-5-5` on 2026-10-02:
  - Forced `tool_choice` returns a 400 on Sonnet/Opus 5.5.
  - `auto` lets the model flatten the action list or answer in prose. That broke prod.
  - The full AgentOutput schema in `output_config.format` is refused with "compiled
    grammar is too large". It compiles at 15 actions and fails at 16.
  - A `thinking` output field trips the `reasoning_extraction` classifier
    (`stop_reason: refusal`), which looked like "Unterminated string" parse errors.

  The runner sends a compact envelope: `{name: enum, params: [{key, value}]}` plus the
  fully typed `done` branch, with per-action parameters in the system prompt. It also
  sets `use_thinking=False` and checks refusals before parsing, and server-side
  fallbacks default to on (`AGENT_LLM_FALLBACKS=off`). Result: 10/10 real runs, no
  step errors. After you change actions or the bridge, run `LiveGrammar` in
  `test_agent.py`.
- **example.com has no `<h1>` any more** (title, one `<p>`, one link). An empty `h1`
  is the correct answer, not a failure.
- Not stealth-equivalent to Scrapling: Patchright's driver patches do not cover
  browser-use's own CDP session. Only the launch flags, the profile and the egress
  carry over. There is no CAPTCHA solving.

## Camoufox sidecar (`services/camoufox/app.py`)

The Italian-residential browser: `/render`, `/eval`, `/screenshot`, `/spa-fetch`
(Akamai), forms (`FORMS.md`). Traps:

- **Playwright handles are thread-bound.** `/recycle` and dead-browser recovery
  swap the executor thread; `_ensure_page` / `_ensure_render_browser` record the
  owning thread and rebuild a foreign handle locally, and `_DEAD_BROWSER` also
  matches `cannot switch to a different thread` (fresh thread + one retry).
  Without that, every later render 502s and the toolkit silently falls back to
  the wrong-country exit — observed live 2026-09-27.
- **`/render` does not check certificates**, like Scrapling: 143 first attempts in 3 h
  failed on a missing intermediate or an expired one (2026-12-23). Forms still check.
- **A render waits 20 s for the thread, then 503** (`RENDER_QUEUE_S`; `/eval` and
  `/bytes`, which have no fallback, wait their own timeout). A job that never started
  is cancelled, so no page is rendered for a caller that left.
- **`web_form_inspect` is the agent's first step and is strictly read-only**
  (`form_inspect.py`, mounted with one `register()` call in `app.py`; its
  file is in the Dockerfile `COPY` list). Its guard aborts EVERY mutating
  request on any origin, and it never returns a value. Its `suggested` output
  is the `/form-submit` request, which `test_form_inspect.py` proves by
  submitting it through `run_form` to the loopback fixture.
  `web_form_submit` failures are structured: replay only on
  `retryable:true`, never on `outcome:"unknown"`.
- **Forms are single-attempt, never solver-gated**: CapSolver was removed
  2026-09-29 (last third-party credential; page-minted tokens passed whenever
  any token passed, so it bought nothing) — the endpoint accepts only the
  observation fields `captcha_field` / `require_captcha_token`. Text is typed
  keystroke-by-keystroke — reCAPTCHA v3 scores behaviour — so never
  reintroduce `.fill(`: `test_form_flow.py` greps for it.
- **One `mouse.move` per click; never a hand-stepped approach.** Forms launch
  with `humanize=True`, which already animates every move; stepping it was
  double humanization and 6–18× the dispatches into Camoufox's input-chain
  deadlock (daijro/camoufox#751: any trajectory point on x==0/y==0) — 32
  `pointer move` parks on 2026-10-01. Click targets are clamped to ≥2 px.
- **Forms measure themselves**: every job logs one `form-run {json}` line (no
  values/tokens/bodies) — phases with durations, per-POST `{n, token,
  mint_age_s}`, egress country/asn, profile, headed, Camoufox version,
  `parked_step`, `nav_error`. Count G1 (`posts` non-empty / all runs) from it
  rather than from caller-side bookkeeping. The live mark is per job
  (`FormLive`), not a module global.

## Named sessions (`web_session`, `services/camoufox/session.py`)

- **The one tool that holds a page between calls under a caller's name**: a
  context + page on a sticky exit, for a login split by the CALLER's wait (a
  SPID SMS code), then same-origin fetches via `eval` in the logged-in page.
- **Own browser, own thread** (`camoufox-session`): never queues behind
  renders, never touches `/spa-fetch`'s warmed page. Steps on one replica are
  serial across its sessions.
- **Replica affinity**: Tools sends every call for a session name to the same
  replica (`pickReplicaFor`, a hash over the sorted IPv4s). A replica-set change,
  a redeploy, `SESSION_IDLE_S` (code default 1800; 21600 on Railway since 2026-12-08 so the BDP login outlives a decisions-loop cycle) or the `SESSION_MAX` (8) eviction ends a
  session; with `create:false` the caller gets `error:"no_session"` and logs in
  again. `GET /sessions` on the sidecar lists them.
- A failed step is data (`results[i].ok=false`, `error`), the session is kept.
- **A dead browser costs only its own sessions.** The session browser dies now and then
  (`Target page, context or browser has been closed`, cause unknown; the log line
  `the session browser (…) died under …` carries what Playwright knows). Until
  2026-12-24 that dropped every session of the replica, a BDP login included, and a page
  that merely closed its own window did too. Now: a page's death ends its session, a
  browser's death the sessions of that browser, both answered as `error:"session_lost…"`
  (log in again, as for `no_session`). When it dies while a session is being opened or on
  its first `goto`, nothing was done yet: it is opened again once, unseen by the caller.
  Any later step is never replayed.
- `SESSION_MAX` is 8 per replica (4 before): past it the least recently used session is
  evicted, which is exactly what an idle login is. Close test sessions, open few.
- **Frames and recording** (2026-12-21, for Siena's CX audit agent): a step's
  `frame` (regex on frame URL/name) or `frame_selector` resolves to a Playwright
  `Frame`, so the same helpers drive cross-origin chat widgets; `press` and
  `screenshot` stay on the page (keyboard focus follows the frame anyway).
  `record` sets `record_video_dir` on the context; the webm only exists once the
  context closes, so `close` + `return_video` reads it, returns base64 under
  `SESSION_VIDEO_MAX_BYTES` and always deletes the temp dir (eviction and a dead
  browser delete it too).
- `ignore_https_errors` (creation only) exists because Firefox does not fetch a
  missing intermediate: `*.giustizia.it` serves the wrong chain
  (`SEC_ERROR_UNKNOWN_ISSUER` on `/render`), which Chrome papers over by AIA.
- **Exits are names, set by the deployment** (`exits.py`, `docs/proxies.md`): `PROXY_URL`
  is `default`, `EXITS` adds others, `proxy` on creation picks one. No provider is named or
  known in the code (`neutral.test.ts` fails on one); its syntax lives in the URL, as
  `{country:IT}` and `{session}`. A URL without `{session}` rotates per request on some
  providers, which breaks Akamai pages, forms and logins.
  - Before a session opens, `exits.check` asks the proxy for one CONNECT. A refusal is data,
    `exit_unavailable` + `retry_after_s`, not a 502, and no browser is launched for it.
  - Closing a session and opening it again under the same name takes the exit's next URL.
  - **`services/exits` owns the login of a proxy that limits logins** (optional service,
    standard library only). Measured 2026-12-24 on one: five new servers accepted, then
    new ones refused with 407 for minutes, while servers in use always kept accepting. So
    each port is one fixed server, a refusal stops every new login for `PAUSE_S`, and
    nothing ever tries "the next one". Never test servers in bulk.
  - The sessions' browser launches through the first session's own exit, so its geoip
    lookup does not depend on another one being up.
- **`country: "US"`** (creation only; ISO alpha-2) fills `{country}` for that session and
  gives its context the matching locale, timezone and Accept-Language. An exit whose URL
  has no `{country}` answers `bad_country`. Added for the CX audit: US stores hide or
  change their chat for Italian visitors.

## Forms on the shared Camoufox (`CAMOUFOX_ROLE`, measured)

- **One Camoufox, on purpose.** A dedicated forms service was tried
  2026-10-02/03 and removed: once the pre-POST fixes landed (exit rotation,
  reCAPTCHA readiness gate, nav/launch retries), the SHARED replica reached a
  POST on 30/30 oracle runs while serving 368 renders, 234 spa-fetches and 42
  recycles in the same window — the dedicated one did 31/31. The earlier
  "host degradation" (12/18 failures on cf156g) is gone with those fixes.
- `CAMOUFOX_ROLE=forms` and `CAMOUFOX_FORMS_URL` (fallback `CAMOUFOX_URL`)
  remain as an escape hatch: set both to split forms out again in minutes,
  with the forms' env (`PROXY_URL`, `FORM_PROFILE_DIR` on the volume). Only
  do it with an A/B like the one above.
- Restart policy is `ALWAYS`: a parked form sheds the process with exit(1),
  and `ON_FAILURE` (max 10) once left Camoufox permanently Crashed.
- **Score-gated exits**: a headed `web_form_submit` without a pinned
  `exit_session` probes up to `score_gate_tries` (3) exits on our oracle with
  its own launch config and runs on the first scoring ≥ `score_threshold`
  (0.7); none → `503 retryable {error:"no_scoring_exit", form_submissions:0}`.
  Nothing reaches the target before the gate passes. Probes spend the
  caller's `timeout_ms` (max 360000; a gated wizard ≈ 240 s + 90 s). Every
  verdict feeds the exit blocklist, which skips an IP or ASN whose MEAN is
  under the threshold. `diagnostics.score_gate` records what was tried. The
  implicit gate is skipped (`timeout_too_short`) below 165 s (305 s for a
  wizard), i.e. at the 120 s default.
- **The gate cannot pick the winner** (Atoka 2026-10-03: passing exits
  scored 0.7–0.9, step-0 refusals 0.7–0.8 — the target scores per site).
  `retry_on_captcha_rejection` (0–4, `form_retry.py`) re-attempts ONLY an
  explicit step-0 CAPTCHA refusal (one 2xx POST, same URL, every error node
  matching `captcha_rejection_text`) on a new context + new exit, re-gated;
  never with a pinned exit/profile, never past the deadline. `timeout_ms` may
  then go to 540000 (undici's 600 s header timeout minus the client slack).
  `form_submissions` is the total; `attempts[]` lists each.

## reCAPTCHA v3 score oracle (G2)

- **Tune against our key, never a third party.** Tools serves
  `/oracle/recaptcha` (Atoka-shaped: mint inside the submit listener) and does
  siteverify; it is outside the Bearer auth on purpose (the browser carries no
  key) and 404s unless `RECAPTCHA_ORACLE_SITEKEY`/`SECRET` are set on Tools.
  The key is registered for `tools-production-d199.up.railway.app` only, so a
  local page cannot mint. The Camoufox copies of those vars are unused.
- `web_form_score_probe` / `web_form_warm` / `web_form_exit_select` /
  `web_form_exits` are REST-only (`/api/v0/...`, not MCP) and run the forms'
  own launch path (`score_probe.py`). Bench:
  `.claude/skills/tools-health/scripts/score_bench.py --n 20`.
- **Profiles need a volume**: `FORM_PROFILE_DIR` unset = temp dir = wiped per
  deploy. Sticky exits (`FORM_PROFILE_STICKY_EXIT`, `sticky_exit`) and the
  exit blocklist live there too.
- **Camoufox version is a deploy-level A/B**: one pinned browser per image;
  bench with `--label`, deploy, bench again, `--report` both.
- **`mint_age_s` is not a token age**: it counts from the last
  `api2/reload` response, and api.js reloads on load too. Whether a wizard
  POST re-sent step0's token is `submission_tokens[].same_as_first`.

## Deploy lore (Railway, project `3375ebc9…`)

- **Tools does not auto-deploy on push.** After a commit, run
  `railway redeploy --service Tools --from-source`; a bare `redeploy` re-runs the
  same build and picks up nothing. `--from-source` builds the latest **commit** —
  uncommitted changes are not included. (Why Tools is exempt from auto-deploy is
  unconfirmed; observed on the 2026-09-27 removal push.)
- **A push rebuilds a sidecar iff it touches that sidecar's directory**
  (observed both ways: `services/scrapling/**` changes rebuilt Scrapling,
  `services/camoufox/**` rebuilt Camoufox, pushes touching neither left both
  alone; Camoufox also shows SKIPPED records on non-matching pushes). A
  docs/packages-only push should build nothing — verify with
  `railway service list` rather than assuming.
- `railway down -s <svc> --yes` is the off switch (status may read `Failed` after
  a graceful stop; the logs show `Stopping Container`). Never `scale=0`.
- **Railway's edge drops a request after 5 min with no bytes** (15 min while
  bytes flow; measured 2026-10-03). Forms with `score_gate` +
  `retry_on_captcha_rejection` run 300–540 s, `web_agent` up to 300 s; twice the
  client got an empty-body error at ~300 s while the sidecar was still working,
  turning real form outcomes into unknowns. `packages/api/src/heartbeat.ts` is
  the fix: REST calls still running after `HEARTBEAT_MS` (20 s) commit
  `200 application/json` and write a space every 20 s before the JSON (so past
  20 s the status is always 200 and the body's `error`/`isError` is the truth);
  `/mcp` writes `: ping` SSE comments on the tools/call stream (SDK 1.26 answers
  POSTs as SSE and has no ping hook, so they go on the Node response between
  its events). Do not add compression or any buffering proxy in front of these
  routes; never make a long call silent again.
- Public TCP proxies (`railway tcp-proxy`) are debug-only and must be deleted
  when done; they are public hosts. Scrapling's `/healthz` is otherwise reachable
  only on the private network (set `SCRAPLING_HEALTHZ` for the health skill).

## QA

- `pnpm typecheck && pnpm build && pnpm test` runs vitest in toolkit, api and
  cli. Every test fakes the sidecars at global `fetch` (toolkit `test/sidecars.ts`),
  so nothing touches the network. The suites cover routing, the symmetric
  fallback, the local markdown renderer, the sidecar client's breaker and
  deadlines, form outcome mapping, wayback/searxng, the crawl deadline, REST
  validation, auth (Bearer or `?api_key=`, never `X-API-Key`), MCP over HTTP and
  the SIGTERM drain (`api/test/server.test.ts` boots the real server on loopback).
- `pnpm test:coverage` is the same run with v8 coverage (text + `coverage/lcov.info`
  per package). It **fails below the thresholds** in each `vitest.config.ts`:
  toolkit 80% lines / 70% branches, api 80% lines, cli 60% lines. CI runs it and
  uploads the lcov files as the `lcov` artifact. New code without tests can
  push a package under its bar, so add tests in the same change.
- `pnpm test:py` runs the Scrapling pure functions (Scrapling stubbed).
  `pnpm test:py:coverage` reports Python coverage for Scrapling and for the
  browser-free Camoufox form tests (needs `coverage`, plus `fastapi`/`httpx`, or
  `fastapi`/`pydantic`/`playwright` for Camoufox). It reports only and is not gated.
  `ci.yml` runs all of this on every push/PR; `forms.yml` stays separate.
  The live API is still the oracle: POST `/api/v0/{tool}` with the Bearer key and
  assert `mode`/`status`/`renderer`, never liveness alone.
- SIGTERM drains: `/health` turns 503, in-flight calls finish, exit after at most
  `DRAIN_TIMEOUT_MS` (60 s). Railway only waits `RAILWAY_DEPLOYMENT_DRAINING_SECONDS`.
- SearXNG is pinned (`2026.9.30-a9d990033`); `google_sorry_fix.py` exits 1 when a
  patch neither applies nor is upstream, failing the build. Patch 1 (302/sorry)
  is upstream as of that tag.
- `.claude/skills/tools-health` diagnoses/heals the stack (`health.py`,
  `heal.py`); `references/signatures.md` maps every observed failure signature to
  its confirmed cause and fix. Read it before interpreting a probe.

## Forms: measured defaults (2026-10-05)

- `web_form_submit` defaults: headed, no score gate (`score_gate: true` to
  opt in), `retry_on_captcha_rejection: 3` (refusals AND any zero-POST
  failure, on a fresh exit), `timeout_ms: 300000`, `FORM_PACING=lab` on
  Camoufox. Measured on Atoka: 35/35 calls end to end, ~57 s per call.
  `pacing: "lab_fast"` types faster but is refused more (63% vs 76% per
  attempt) — slower per call overall; not a default.
- Camoufox runs **2 replicas** (`railway scale --service Camoufox eu-west=2`);
  form profiles are ephemeral (`FORM_PROFILE_DIR=/tmp/form-profiles`, the
  `camoufox-volume` is detached, kept). Forms are serial per replica, and
  Tools spreads form calls over the replicas' IPv4 addresses
  (`pickReplica` in sidecar.ts) — plain fetch reuses one connection and put
  every call on the first replica. 4 parallel calls: ~175 s, not ~240 s.
- A POST nothing answers ends the walk after `FORM_POST_NO_ANSWER_S` (90 s)
  as `outcome_unknown`. Repeated render-browser deaths (4 in 10 min) shed
  the process instead of leaking browsers until the replica freezes.
- Benches from a laptop must run under `caffeinate`: a sleeping Mac drops the
  open request silently and looks exactly like a hung sidecar.

## Forms throughput on one reCAPTCHA v3 site (Atoka, 2026-10-05)

Production: Camoufox **5 replicas**, `FORM_CONCURRENCY=1`, `FORM_PROFILE_POOL=4`,
`FORM_FINGERPRINT_DIVERSIFY=1`, `FORM_RETRY_GATE=0`, Tools
`FORM_SITE_CONCURRENCY=5`. Measured (40 calls, 5 in flight): 39/40 ok, 66% per
attempt, **one success every 21.3 s**.

| setup | per attempt | s / success |
|---|---|---|
| 2 replicas, blank profiles | 83% (2 in flight) | 46 |
| 4 replicas, blank profiles | 50% | 82 |
| 4 replicas, warmed pool + diversity | 68% | 34 |
| 5 replicas, pool, ungated retries | 66% | **21.3** |
| 6 replicas, same | 47% | 27.5 |
| 2 forms per container (CPU shared) | 30% | — |

- Acceptance falls past ~5 parallel sessions on one site (Google scores the
  site's traffic) and when browsers share a container. Do not add replicas or
  `FORM_CONCURRENCY` to speed up a single reCAPTCHA site.
- Warmed profiles + per-session fingerprints were the lever (50% -> 68% at 4
  in flight). Retry score-gating cost more queue time than it saved once
  profiles were warm.
- `FORM_SITE_CONCURRENCY` in Tools caps per-site parallelism: it must be >=
  the parallelism you mean to test, or the test silently measures the cap.

