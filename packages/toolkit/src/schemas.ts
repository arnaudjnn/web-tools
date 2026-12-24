import { z } from 'zod';
import { COMPANY_FORMATS, COMPANY_SEARCHES } from './company.js';
import { FORMATS } from './extract.js';

/**
 * The longest browser run Scrapling allows (MAX_FETCH_MS in
 * services/scrapling/app.py; a test keeps the two equal). Fetch-shaped tools
 * reject anything above it instead of letting the sidecar cap it silently.
 */
export const MAX_FETCH_TIMEOUT_MS = 90_000;
/** web_map: links returned at most. */
export const MAX_MAP_LINKS = 5000;
/** web_crawl: URLs per call, and the whole call's wall-clock budget. */
export const MAX_CRAWL_URLS = 20;
export const CRAWL_DEADLINE_MS = 300_000;



/**
 * Firecrawl's /scrape `formats`, the deterministic ones: markdown, links, emails,
 * phoneNumbers, plus vatNumbers (checksum-valid EU VAT numbers; Firecrawl has none).
 * Absent, a tool answers exactly as it did before formats existed.
 */
export const Formats = z
  .array(z.enum(FORMATS))
  .min(1)
  .optional()
  .describe(
    'What to return per page, as in Firecrawl\'s /scrape formats: "markdown", "links" (absolute http(s) ' +
      'links), "emails", "phoneNumbers" (tel: links, international or labelled numbers), "vatNumbers" ' +
      '(EU VAT numbers whose python-stdnum checksum holds, with the text around each; a bare number ' +
      'after an Italian label such as "P.IVA" counts as IT). Phones are E.164, validated by libphonenumber. ' +
      'With formats, the result is JSON.',
  );

export const WebSearchInput = z.object({
  query: z.string().min(1).describe('The search query'),
  limit: z
    .number()
    .min(1)
    .max(20)
    .optional()
    .describe('Max number of results (default: 10)'),
  engines: z
    .string()
    .optional()
    .describe(
      'Comma-separated list of engines to use (e.g. "yahoo", "yahoo,bing"). Overrides the default engines. "yahoo" is fetched by a stealth browser on a residential exit ("yahoo-it": the same through the exits this deployment names in SEARCH_EXITS) and honours site: (use it for site:linkedin.com/in); each listed engine is asked separately and merged.',
    ),
  page: z.number().int().min(1).max(5).optional().describe('Results page (default 1)'),
  formats: Formats.describe(
    'As Firecrawl\'s /search scrapeOptions: each result is also fetched and these formats added to it ' +
      '("markdown", "links", "emails", "phoneNumbers", "vatNumbers"), 3 at a time.',
  ),
});

export const WebCompanySiteInput = z.object({
  name: z.string().min(2).describe('The company\'s registered or trading name, e.g. "AGENZIA IL TIMONE S.N.C. DI MAURO CORDANO & C."'),
  vat: z
    .string()
    .optional()
    .describe('Its VAT number ("IT01234567897" or "01234567897"). Without it nothing can be proved: no `match`, only the sites read.'),
  city: z.string().optional().describe('Its town, which narrows the name search ("Rapallo")'),
  country: z.string().length(2).optional().describe('ISO country of the VAT number (default "IT")'),
  limit: z.number().int().min(1).max(5).optional().describe('Candidate sites read at most per search (default 3; up to 3 searches)'),
  by: z
    .array(z.enum(COMPANY_SEARCHES))
    .min(1)
    .optional()
    .describe('Which searches to run: "vat" (the quoted number), "name" (default both, the number first). Yahoo, which the name uses, refuses after some 100 searches: for a batch pass ["vat"]'),
  engines: z.string().optional().describe('Search engines for every query (default: "yahoo-it" for the name, SearXNG\'s for the quoted VAT number)'),
  formats: z
    .array(z.enum(COMPANY_FORMATS))
    .min(1)
    .optional()
    .describe('What to return per site read: "emails", "phoneNumbers", "vatNumbers" (default all three), "links" (its homepage links)'),
});

export const WebFetchInput = z.object({
  url: z.string().url().describe('URL to fetch'),
  f: z
    .enum(['raw', 'fit'])
    .optional()
    .describe(
      'Content filter: fit = <body> content only (default), raw = whole document. ' +
        'Both strip scripts, styles and hidden content.',
    ),
  // No engine/mode knob on purpose. Which fetcher runs, whether it goes out
  // through the residential proxy, and whether it solves a JS challenge are
  // decided under the hood (by host, then by escalation on evidence of a
  // challenge). Callers ask for a URL; picking the way to reach it is this
  // service's job, not theirs.
  delay: z
    .number()
    .min(0)
    .max(60)
    .optional()
    .describe(
      'Seconds to settle after the page is stable, before returning (default: 0 — ' +
        'the fetcher already waits for stability). Raise for pages that hydrate slowly.',
    ),
  formats: Formats,
});

export const WebHtmlInput = z.object({
  url: z.string().url().describe('URL to fetch'),
  // No engine/mode knob — see WebFetchInput. The parameters below are about how
  // the PAGE should be treated, not which backend runs it: a list that
  // lazy-loads into collapsed accordions is not fetchable without expanding
  // them, whichever fetcher is used. They are honoured where the backend
  // supports them and ignored where it does not.
  network_idle: z
    .boolean()
    .optional()
    .describe('Wait for the network to go quiet before returning (default: false)'),
  wait_until: z
    .enum(['load', 'domcontentloaded', 'networkidle', 'commit'])
    .optional()
    .describe('Navigation wait condition (default: load)'),
  wait_ms: z
    .number()
    .min(0)
    .max(60000)
    .optional()
    .describe('Extra settle time after load, in milliseconds'),
  click_all: z
    .array(z.string())
    .optional()
    .describe(
      'CSS selectors to click (every match) before capturing — for lists that lazy-load into ' +
        'collapsed accordions or tabs, whose content is absent otherwise.',
    ),
  settle_ms: z
    .number()
    .min(0)
    .max(30000)
    .optional()
    .describe('Time to let AJAX settle after click_all (default: 3000)'),
  fresh_ip: z
    .boolean()
    .optional()
    .describe(
      'Serve this request from a new browser context on a new exit IP, with clean cookies — ' +
        'for targets metered per IP. Costs ~1s.',
    ),
  timeout_ms: z
    .number()
    .min(1000)
    .max(MAX_FETCH_TIMEOUT_MS)
    .optional()
    .describe(`Upstream fetch timeout in milliseconds (default: 60000, max: ${MAX_FETCH_TIMEOUT_MS})`),
});

export const WebScreenshotInput = z.object({
  url: z.string().url().describe('URL to screenshot'),
  screenshot_wait_for: z
    .number()
    .min(0)
    .max(60)
    .optional()
    .describe('Seconds to wait before capture (default: 2)'),
});

export const WebPdfInput = z.object({
  url: z.string().url().describe('URL to convert to PDF'),
});

export const WebExecuteJsInput = z.object({
  url: z.string().url().describe('URL to execute scripts on'),
  scripts: z
    .array(z.string())
    .min(1)
    .describe('List of JavaScript snippets to execute in order'),
});

export const WebCrawlInput = z.object({
  urls: z
    .array(z.string().url())
    .min(1)
    .max(MAX_CRAWL_URLS)
    .describe(
      `URLs to crawl (max ${MAX_CRAWL_URLS}, a few at a time); each is fetched and rendered to markdown. ` +
        `The whole crawl stops after ${CRAWL_DEADLINE_MS / 1000}s; URLs not reached by then come back ` +
        'with success:false.',
    ),
  css_selector: z
    .string()
    .optional()
    .describe('Convert only elements matching this CSS selector to markdown (per page)'),
  timeout_ms: z
    .number()
    .min(1000)
    .max(MAX_FETCH_TIMEOUT_MS)
    .optional()
    .describe(`Per-URL fetch timeout in milliseconds (default: 60000, max: ${MAX_FETCH_TIMEOUT_MS})`),
  formats: Formats,
});


/** Firecrawl's /map: the URLs a site exposes, from its sitemaps and its homepage's links. */
export const WebMapInput = z.object({
  url: z.string().min(1).describe('The site: a URL or a bare domain ("example.com")'),
  search: z
    .string()
    .optional()
    .describe(
      'Orders the links by relevance to these words (matched in the URL and the link text), e.g. ' +
        '"contatti privacy chi siamo"; links matching none follow in site order.',
    ),
  sitemap: z
    .enum(['skip', 'include', 'only'])
    .optional()
    .describe('include (default): sitemaps and homepage links; only: sitemaps alone; skip: homepage links alone'),
  include_subdomains: z.boolean().optional().describe('Keep links on subdomains of the site (default true)'),
  ignore_query_parameters: z
    .boolean()
    .optional()
    .describe('Drop the query string, so ?page=2 and ?page=3 are one link (default true)'),
  limit: z
    .number()
    .int()
    .min(1)
    .max(MAX_MAP_LINKS)
    .optional()
    .describe(`Max links returned (default and max ${MAX_MAP_LINKS})`),
});

export const WebSnapshotsInput = z.object({
  url: z.string().describe('URL to check for snapshots'),
  from: z.string().optional().describe('Start date in YYYYMMDD format'),
  to: z.string().optional().describe('End date in YYYYMMDD format'),
  limit: z
    .number()
    .optional()
    .describe('Max number of snapshots to return (default: 100)'),
  match_type: z
    .enum(['exact', 'prefix', 'host', 'domain'])
    .optional()
    .describe('URL matching strategy (default: exact)'),
  filter: z
    .array(z.string())
    .optional()
    .describe('CDX API filters (e.g. ["statuscode:200", "mimetype:text/html"])'),
});

export const WebArchiveInput = z.object({
  url: z.string().describe('URL of the page to retrieve'),
  timestamp: z.string().describe('Timestamp in YYYYMMDDHHMMSS format'),
  original: z
    .boolean()
    .optional()
    .describe('Get original content without Wayback Machine banner (default: false)'),
});

export const WebBytesInput = z.object({
  url: z.string().url().describe('URL of the binary to download (e.g. a PDF)'),
  timeout_ms: z.number().min(1000).max(180000).optional().describe('Fetch timeout (default: 60000)'),
});

// One control to fill; web_form_inspect's fields[].selector/action map 1:1.
const FormField = z.object({
  selector: z.string().describe('CSS selector of the control (from web_form_inspect)'),
  value: z.string().optional().describe('Text to type, or the option value for action=select'),
  action: z.enum(['type', 'check', 'select']).optional().describe('Default: type'),
});

const ProfileName = z
  .string()
  .regex(/^[A-Za-z0-9][A-Za-z0-9._-]*$/)
  .max(64);

export const WebFormResultInput = z.object({
  job_id: z.string().min(1).describe('The job_id an async web_form_submit returned'),
});

export const WebFormSubmitInput = z.object({
  url: z.string().url().describe('URL of the page holding the form'),
  async: z
    .boolean()
    .optional()
    .describe('Return {job_id} at once and run the submission in the background; poll web_form_result. Use it to queue many forms'),
  fields: z.array(FormField).describe('Controls to fill, in order. Never include honeypot_candidates'),
  submit: z.string().describe('CSS selector of the submit control, clicked exactly once'),
  dismiss: z.array(z.string()).optional().describe('Cookie-banner selectors clicked before filling'),
  success_url: z.string().optional().describe('Regex; a final URL matching it means success'),
  submission_urls: z
    .array(z.string().url())
    .min(1)
    .max(10)
    .optional()
    .describe('Same-origin POST URLs counted as the submission (default: url)'),
  captcha_field: z.string().min(1).max(100).optional().describe('POST field checked for token presence (never its value)'),
  require_captcha_token: z.boolean().optional().describe('Block the POST when captcha_field is empty; no retry'),
  ready_expression: z.string().min(1).max(2000).optional().describe('Main-world boolean expression required before clicking submit'),
  inspect_only: z.boolean().optional().describe('Navigate only (no fill/click); prefer web_form_inspect'),
  wait_until: z.enum(['load', 'domcontentloaded', 'networkidle', 'commit']).optional(),
  wait_ms: z.number().min(0).max(60000).optional().describe('Settle after load (default: 4000)'),
  settle_ms: z.number().min(1000).max(120000).optional().describe('Wait for the outcome (default: 20000)'),
  timeout_ms: z
    .number()
    .min(1000)
    .max(540000)
    .optional()
    .describe(
      'Whole-run deadline incl. any retries (default: 300000, room for a few ~55 s attempts; a gated wizard needs more). Above 360000 only with retry_on_captcha_rejection',
    ),
  fresh_ip: z.boolean().optional().describe('New context + exit IP (default: true)'),
  exit_session: z
    .string()
    .optional()
    .describe('Pin the exit IP: the same token reuses the same IP (keep one that passed)'),
  profile: ProfileName.optional().describe(
    'Named persistent browser profile: cookies + fingerprint reused across calls (default: isolated)',
  ),
  headed: z.boolean().optional().describe('Headed browser under Xvfb (default: true; reCAPTCHA v3 scores headless at 0)'),
  gate_text: z
    .string()
    .min(1)
    .max(300)
    .optional()
    .describe('Wizard: regex on a button/link shown after the first POST; clicked once'),
  step2: z
    .array(FormField)
    .optional()
    .describe("Wizard: the second step's controls, filled only if that step renders"),
  step2_submit: z
    .string()
    .min(1)
    .max(300)
    .optional()
    .describe("Wizard: step2's submit selector (default: 'form button')"),
  completion_markers: z
    .array(z.string().min(1))
    .max(10)
    .optional()
    .describe('Wizard: regexes on body text meaning done when the URL never changes'),
  sticky_exit: z
    .boolean()
    .optional()
    .describe("With a profile: reuse the exit pinned in the profile (pin one on first use). Default: the sidecar's FORM_PROFILE_STICKY_EXIT"),
  stop_after_posts: z
    .number()
    .int()
    .min(1)
    .max(3)
    .optional()
    .describe('Wizard warm-up: return after this many POSTs (1 = first step only)'),
  score_gate: z
    .boolean()
    .optional()
    .describe(
      'Probe candidate exits on our reCAPTCHA oracle first (same launch config) and run the form on the first that scores >= score_threshold. Default: off (retries on a fresh exit are faster at the same success); true enables. Nothing reaches the target before it passes; no passing exit = 503 retryable no_scoring_exit',
    ),
  score_threshold: z.number().min(0).max(1).optional().describe('Score gate threshold (default: 0.7)'),
  score_gate_tries: z.number().int().min(1).max(6).optional().describe('Exits the score gate probes at most (default: 3)'),
  retry_on_captcha_rejection: z
    .number()
    .int()
    .min(0)
    .max(4)
    .optional()
    .describe(
      'Fresh attempts (new context, new exit) after an explicit step-0 CAPTCHA refusal (one 2xx POST, same URL, every error node matching captcha_rejection_text) or any provably zero-POST failure. Never with a pinned exit_session/profile; each must fit timeout_ms. Default 3; 0 = single attempt. Result adds attempts[] and form_submissions is the total',
    ),
  pacing: z
    .enum(['auto', 'fast', 'lab', 'lab_fast', 'default'])
    .optional()
    .describe("Input cadence. auto (default): human typing rhythm when the page loads a CAPTCHA (reCAPTCHA, hCaptcha, Turnstile...), fast when it loads none. fast / lab force one"),
  captcha_rejection_text: z
    .string()
    .min(1)
    .max(300)
    .optional()
    .describe("Regex (case-insensitive) every error node of the re-rendered form must match (default: 'error verifying recaptcha|captcha (?:non |in)?valid|recaptcha')"),
  captcha_lib_direct: z
    .boolean()
    .optional()
    .describe(
      "Fetch reCAPTCHA's static library files (www.gstatic.com/recaptcha/releases/...) direct instead of through the exit, falling back to the exit on failure; identity-bearing google.com requests always use the exit. Default: the sidecar's FORM_CAPTCHA_LIB_DIRECT (off)",
    ),
  prelude: z
    .array(
      z.object({
        url: z.string().url(),
        dwell_ms: z.number().min(1000).max(120000).optional(),
        scroll: z.boolean().optional(),
      }),
    )
    .max(5)
    .optional()
    .describe(
      'Session warm-up: pages visited on the form browser context BEFORE its URL (same exit, same cookies — a direct form hit is a reCAPTCHA-v3 tell). Per step: url, dwell_ms (default 10-30 s), scroll. A failed page never fails the run',
    ),
});

export const WebFormInspectInput = z.object({
  url: z.string().url().describe('URL of the page holding the form'),
  wait_until: z.enum(['load', 'domcontentloaded', 'networkidle', 'commit']).optional(),
  wait_ms: z.number().min(0).max(60000).optional().describe('Settle after load so late forms/banners render (default: 4000)'),
  timeout_ms: z.number().min(1000).max(180000).optional().describe('Whole-run deadline (default: 60000)'),
  fresh_ip: z.boolean().optional().describe('New context + exit IP (default: true)'),
  exit_session: z.string().optional().describe('Pin the exit IP; reuse the token in web_form_submit to submit from the same IP'),
  profile: ProfileName.optional().describe('Named persistent profile; the visit warms it for a later submit'),
  headed: z.boolean().optional().describe('Headed browser (as web_form_submit)'),
});

export const WebEvalInput = z.object({
  url: z.string().url().describe('URL to open'),
  js: z
    .string()
    .describe('JS expression or IIFE evaluated in the page; must return JSON-serialisable data'),
  wait_until: z
    .enum(['load', 'domcontentloaded', 'networkidle', 'commit'])
    .optional()
    .describe('Navigation wait condition (default: networkidle)'),
  wait_ms: z.number().min(0).max(60000).optional().describe('Extra settle time after load (default: 6000)'),
  timeout_ms: z.number().min(1000).max(180000).optional().describe('Navigation timeout (default: 90000)'),
  fresh_ip: z
    .boolean()
    .optional()
    .describe(
      'Serve this one request from a new browser context on a new exit IP, with clean cookies — ' +
        'for targets metered per IP. Costs ~1s, unlike web_recycle.',
    ),
});

export const WebSpaFetchInput = z.object({
  base_url: z.string().url().describe('Origin to warm and fetch against'),
  warm_path: z.string().optional().describe('Path navigated to warm the sensor (default: /)'),
  method: z.string().optional().describe('HTTP method for the in-page fetch (default: GET)'),
  path: z.string().describe('Same-origin path for the in-page fetch'),
  body: z.record(z.unknown()).nullable().optional().describe('JSON body, sent as a JSON string'),
  accept: z.string().optional().describe('Accept header (default: application/json)'),
  sensor_wait_ms: z
    .number()
    .min(0)
    .max(120000)
    .optional()
    .describe('Time spent seeding the sensor on a (re)warm (default: 20000)'),
  mature_probe: z
    .record(z.unknown())
    .nullable()
    .optional()
    .describe(
      'Optional {method,path,body,accept} probe used during warmup: interaction loops until this ' +
        'stops returning 403, i.e. until the sensor cookie is accepted.',
    ),
  mature_max_tries: z.number().min(1).max(20).optional().describe('Maturation attempts (default: 6)'),
  timeout_ms: z.number().min(1000).max(300000).optional().describe('Client timeout (default: 180000)'),
});

const SessionStep = z.object({
  action: z
    .enum(['goto', 'wait', 'wait_url', 'wait_selector', 'click', 'fill', 'type', 'press', 'eval', 'url', 'text', 'buttons', 'screenshot', 'frames'])
    .describe(
      'goto {url, wait_until?} · wait {ms} · wait_url {pattern: regex} · wait_selector {selector, state?} · ' +
        'click {selector | name: regex, role?: button|link} · fill/type {selector | placeholder | label, value} · ' +
        'press {key} · eval {js, arg?} (a function source is called with arg; a promise is awaited) · ' +
        'url · text {max_chars?} · buttons (visible controls) · screenshot {full_page?} (base64 PNG) · ' +
        'frames (child frames: url, name, iframe id/title). Add frame or frame_selector to run a step inside an iframe',
    ),
  frame: z
    .string()
    .optional()
    .describe("Run the step inside the first frame whose URL or name matches this regex (cross-origin iframes such as chat widgets included); waits for it to appear. Not for goto, wait, wait_url, press, screenshot"),
  frame_selector: z.string().optional().describe('Run the step inside the iframe this CSS selector names'),
  url: z.string().optional(),
  wait_until: z.enum(['load', 'domcontentloaded', 'networkidle', 'commit']).optional(),
  ms: z.number().min(0).max(120000).optional(),
  pattern: z.string().optional(),
  selector: z.string().optional(),
  state: z.enum(['attached', 'detached', 'visible', 'hidden']).optional(),
  name: z.string().optional(),
  role: z.string().optional(),
  placeholder: z.string().optional(),
  label: z.string().optional(),
  value: z.string().optional(),
  delay_ms: z.number().min(0).max(1000).optional(),
  key: z.string().optional(),
  js: z.string().optional(),
  arg: z.unknown().optional(),
  max_chars: z.number().min(1).max(200000).optional(),
  full_page: z.boolean().optional(),
  timeout_ms: z.number().min(100).max(180000).optional(),
  optional: z.boolean().optional().describe('A failure is recorded and the next step runs (default: stop)'),
});

export const WebSessionInput = z.object({
  session: z
    .string()
    .regex(/^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/)
    .describe('Caller-chosen session name; the same name reaches the same live page'),
  steps: z.array(SessionStep).max(50).optional().describe('Run in order; one result per step'),
  create: z.boolean().optional().describe('Open the session if missing (default: true); false answers error "no_session"'),
  close: z.boolean().optional().describe('Close the session (steps ignored)'),
  record: z.boolean().optional().describe('On creation: record the page as a webm video (1152x800)'),
  return_video: z
    .boolean()
    .optional()
    .describe('With close: return the recording as video {mime, bytes, base64}, or video.error past SESSION_VIDEO_MAX_BYTES (40 MB)'),
  exit_session: z.string().optional().describe('On creation: pin the exit token (same token = same IP)'),
  ignore_https_errors: z
    .boolean()
    .optional()
    .describe('On creation: accept a certificate chain the browser cannot build (an origin missing its intermediate)'),
  country: z
    .string()
    .regex(/^[A-Za-z]{2}$/)
    .optional()
    .describe(
      'On creation: exit country, ISO 3166-1 alpha-2 (e.g. US). The exit moves there and the page gets that country\'s locale, timezone and Accept-Language. Default: the exit\'s own country. Only for an exit whose URL takes a country',
    ),
  proxy: z
    .string()
    .regex(/^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$/)
    .optional()
    .describe('On creation: the name of an exit this deployment configures (EXITS; default: its PROXY_URL). An exit that refuses answers error "exit_unavailable" with retry_after_s. A session closed and opened again under the same name takes the next address of its exit'),
  timeout_ms: z.number().min(1000).max(540000).optional().describe('Client timeout (default: 180000)'),
});

export const WebAgentInput = z.object({
  task: z.string().min(1).max(4000).describe('What to do, in plain language'),
  start_url: z.string().url().optional().describe('Page opened before the first step'),
  max_steps: z.number().int().min(1).max(40).optional().describe('Step cap (default: 15)'),
  allowed_domains: z
    .array(z.string().min(1))
    .max(20)
    .optional()
    .describe("Hosts the agent may visit, subdomains included (default: start_url's host)"),
  output_schema: z
    .record(z.unknown())
    .optional()
    .describe('JSON schema (type=object, with properties) the final_result must match'),
  timeout_ms: z
    .number()
    .int()
    .min(10000)
    .max(300000)
    .optional()
    .describe('Whole-run deadline; a partial result comes back at the deadline (default: 180000)'),
  stealth: z.boolean().optional().describe('Residential egress instead of direct (default: false)'),
  allow_mutations: z
    .boolean()
    .optional()
    .describe("Let the agent's own browser send POST/PUT/DELETE (default: false — blocked)"),
  allow_form_submit: z
    .boolean()
    .optional()
    .describe('Give the agent ONE submit through the web_form_submit path (default: false)'),
});

export const WebRecycleInput = z
  .object({})
  .describe('Drop the warmed session and render browser, and take a fresh exit IP. No parameters.');

export const WebUsageStatsInput = z
  .object({})
  .describe('Process-local usage counters. No parameters.');

// REST-only stealth-score diagnostics: the sidecar's pydantic models validate
// the fields (services/camoufox/score_probe.py), so this stays an open record.
export const WebStealthDiagnosticInput = z
  .object({})
  .passthrough()
  .describe('Passed through to the Camoufox stealth-score endpoint (fields: score_probe.py).');
