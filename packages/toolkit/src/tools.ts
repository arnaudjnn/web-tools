import type { z } from 'zod';
import {
  WebSearchInput,
  WebFetchInput,
  WebHtmlInput,
  WebScreenshotInput,
  WebPdfInput,
  WebExecuteJsInput,
  WebCrawlInput,
  WebMapInput,
  WebCompanySiteInput,
  WebSnapshotsInput,
  WebArchiveInput,
  WebBytesInput,
  WebEvalInput,
  WebSpaFetchInput,
  WebSessionInput,
  WebRecycleInput,
  WebUsageStatsInput,
  WebFormSubmitInput,
  WebFormInspectInput,
  WebFormResultInput,
  WebAgentInput,
  WebStealthDiagnosticInput,
} from './schemas.js';
import type { ToolDefinition, ToolName } from './types.js';

export const tools: ToolDefinition[] = [
  {
    name: 'web_search',
    description: 'Search the web via SearXNG and return results.',
    parameters: WebSearchInput,
    output: 'data',
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_fetch',
    description:
      'Fetch a URL and return its content as clean markdown, fetched and rendered by the ' +
      'Scrapling sidecar (JS-challenge solving included). Sites that refuse a direct visitor are ' +
      'read through the deployment\'s proxy. Pass `formats` ' +
      '(as Firecrawl\'s /scrape) for JSON with links, emails, phoneNumbers or vatNumbers too.',
    parameters: WebFetchInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_html',
    description:
      'Fetch a URL and return the raw HTML as served, plus the upstream status. Use this ' +
      'instead of web_fetch when you need structured markup that markdown conversion ' +
      'destroys — JSON-LD, meta tags, attributes.',
    parameters: WebHtmlInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_screenshot',
    description:
      'Capture a full-page PNG screenshot of a URL, as the routed visitor sees it. Returned as ' +
      'MCP image content (REST: base64 text).',
    parameters: WebScreenshotInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_pdf',
    description:
      'Convert a URL to PDF (Chromium print-to-PDF; sites configured for ' +
      'the proxied browser are rendered there first). Returned as an embedded PDF resource (REST: base64 text).',
    parameters: WebPdfInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_execute_js',
    description:
      'Execute JavaScript snippets on a URL in order and return their results as JSON',
    parameters: WebExecuteJsInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
  {
    name: 'web_crawl',
    description:
      'Crawl one or more URLs, a few at a time, and return one payload whose `results` array ' +
      'holds {url, status_code, success, markdown} per URL (Firecrawl\'s batch scrape); ' +
      '`formats` adds links, emails, phoneNumbers or vatNumbers per URL',
    parameters: WebCrawlInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_map',
    description:
      'List the URLs a site exposes (Firecrawl\'s /map): its sitemaps and its homepage\'s links, ' +
      'deduplicated, optionally ordered by relevance to `search`. Returns {url, links:[{url, title}], ' +
      'sources}. Use it to find a site\'s contact or legal pages before web_crawl.',
    parameters: WebMapInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_company_site',
    description:
      'Find a company\'s own website from its name, proved by the VAT number the site prints. Searches the ' +
      'VAT number, then the name (and town); reads the first results\' homepage and contact/legal pages (as ' +
      'web_fetch formats) and returns as `match` the first site printing that VAT number, not in a web ' +
      'designer\'s credit, on a site listing at most 3 businesses (`exclusive` false when it prints another ' +
      'business\'s number too). Returns {match, candidates (every site read, ' +
      'with its VAT numbers, emails, phones), queries, took_ms}. Without `vat` there is no match, only candidates.',
    parameters: WebCompanySiteInput,
    output: 'data',
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_snapshots',
    description: 'List Wayback Machine snapshots for a URL',
    parameters: WebSnapshotsInput,
    output: 'data',
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_archive',
    description: 'Retrieve an archived page from the Wayback Machine',
    parameters: WebArchiveInput,
    output: 'data',
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_bytes',
    description:
      "Download a URL's raw bytes through a residential exit and return them base64-encoded. " +
      'Use for PDFs and other binaries behind a bot-gated or geo-sensitive origin, where ' +
      'rendering the page as text would lose the document.',
    parameters: WebBytesInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_form_inspect',
    description:
      "Read-only: list a page's visible forms as ready-to-use web_form_submit input. Per form: " +
      'action, method, fields {selector, name, type, action, label, required, placeholder, options}, ' +
      'submit_candidates, honeypot_candidates (never fill these) and a `suggested` request skeleton. ' +
      'Page-wide: captcha provider, cookie_banners (dismiss selectors) and wizard hints. Never ' +
      'fills, clicks or reveals field values; every mutating request is blocked. Radios: check one ' +
      'options[].selector. Safe to retry.',
    parameters: WebFormInspectInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: true,
    },
  },
  {
    name: 'web_form_result',
    description:
      'Poll an async web_form_submit: {job_id, status: queued|running|done, result}. ' +
      'result is the same body a synchronous web_form_submit returns. Jobs are kept 1 h; ' +
      'an unknown job is an unknown outcome (never a reason to resubmit).',
    parameters: WebFormResultInput,
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false,
    },
  },
  {
    name: 'web_form_submit',
    description:
      'Fill fields and click submit ONCE in an isolated residential browser; returns ' +
      "form_submissions, the POST's status, ok and the resulting page. How to: call " +
      'web_form_inspect first, take its `suggested` (add values; skip honeypots), then submit ' +
      'once. Multi-step forms: gate_text, step2, step2_submit, completion_markers. ' +
      'retry_on_captcha_rejection: fresh attempts only after an explicit step-0 CAPTCHA refusal (attempts[] in the result). ' +
      'prelude: pages visited on the form context before its URL (session warm-up; a failed page never fails the run). ' +
      'Replay rule: replay only when the result has retryable:true (nothing was sent); ' +
      'never on outcome:"unknown" (a POST may have left) and never on an answered result. ' +
      'Persist your own reservation before calling.',
    parameters: WebFormSubmitInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
  {
    name: 'web_agent',
    description:
      'Give a browser agent a plain-language task (e.g. "find the pricing page and list the plan ' +
      'names") and get back {final_result, success, steps[{n, action, url}], urls}. It drives a ' +
      'real Chromium, capped by max_steps and timeout_ms, and only visits allowed_domains (default: ' +
      "start_url's host). Pass output_schema for a structured final_result. The agent's browser " +
      'cannot submit forms: POSTs are blocked unless allow_mutations. With allow_form_submit it gets ' +
      'one submit through the web_form_submit path, never retried. Slower and costlier than ' +
      'web_fetch, so use it only when a page needs clicking through. "disabled" means no LLM key is ' +
      'set on the server.',
    parameters: WebAgentInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
  {
    name: 'web_eval',
    description:
      'Evaluate JavaScript in a residential browser page and return its JSON result. Use for ' +
      'driving or inspecting a JS app (open a facet, read the codes behind it) on a site that ' +
      "bot-gates this host's own IP — web_execute_js runs from that IP and cannot reach them.",
    parameters: WebEvalInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
  {
    name: 'web_spa_fetch',
    description:
      'Perform a same-origin in-page fetch on a warmed browser session, for origins that gate ' +
      'requests on an anti-bot sensor cookie. Stateful: one warmed page per (base_url, ' +
      'warm_path), pinned to a sticky residential exit and kept alive so the sensor stays ' +
      'validated. Returns the upstream status and body; a 403 means the sensor has not cleared.',
    parameters: WebSpaFetchInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
  {
    name: 'web_session',
    description:
      'Drive a NAMED browser page that persists between calls, on a sticky ' +
      'proxy exit: run steps (goto, click, fill, wait_url, eval…) and get one result per step. For ' +
      'logins whose steps are split by your own wait (an SMS code), then same-origin fetches via ' +
      'eval in the logged-in page. Sessions end on idle (30 min), eviction or redeploy: an ' +
      '"error":"no_session" (with create:false) or "session_lost" means log in again. close:true ends it.',
    parameters: WebSessionInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: false,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
  {
    name: 'web_recycle',
    description:
      'Drop the warmed session and render browser and take a fresh exit IP. Expensive (a full ' +
      'browser relaunch) and disruptive to any crawl in flight, so reach for it only when an ' +
      'exit IP has been rate-hardened by a target. For a fresh IP on one request, pass ' +
      'fresh_ip to web_eval instead.',
    parameters: WebRecycleInput,
    annotations: {
      readOnlyHint: false,
      destructiveHint: true,
      idempotentHint: false,
      openWorldHint: false,
    },
  },
  {
    name: 'web_usage_stats',
    description:
      'Return process-local usage counters (per-tool call counts, approximate proxy bandwidth, estimated USD cost). In-memory only — resets on container restart; the `started_at` field lets callers detect a restart.',
    parameters: WebUsageStatsInput,
    output: 'data',
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false,
    },
  },
  // REST-only (restOnly): the form browser's reCAPTCHA v3 score against our
  // own oracle — a tuning instrument, not an agent capability. Never on MCP.
  {
    name: 'web_form_score_probe',
    description:
      'One oracle-scored run of the form browser (same path as web_form_submit): {score, egress, exit_session}. ' +
      'Fields: profile, headed, fresh_ip, exit_session, sticky_exit, wait_ms, field_count, action, threshold, timeout_ms, captcha_lib_direct.',
    parameters: WebStealthDiagnosticInput,
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
    restOnly: true,
  },
  {
    name: 'web_form_warm',
    description: 'Warm a named profile on its pinned exit: google.com, youtube.com, then target_url, with dwell and scroll.',
    parameters: WebStealthDiagnosticInput,
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
    restOnly: true,
  },
  {
    name: 'web_form_exit_select',
    description: 'Probe candidate exits with the oracle (blocklisted IPs/ASNs skipped; with `target_url`, ranked and skipped on that host\'s verdict record) and pin the first passing one to `profile`.',
    parameters: WebStealthDiagnosticInput,
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
    restOnly: true,
  },
  {
    name: 'web_form_exits',
    description: 'The exit-quality blocklist, the exits pinned per profile, and per-host target verdicts (`targets`: {host: {asn: {accepted, rejected, other, rate}}}).',
    parameters: WebStealthDiagnosticInput,
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    restOnly: true,
  },
];

export const toolsByName = new Map<string, ToolDefinition>(tools.map((t) => [t.name, t]));

export type ValidationResult =
  | { ok: true; tool: ToolDefinition; params: Record<string, unknown> }
  | { ok: false; status: 400 | 404; error: string; issues?: z.ZodIssue[] };

/**
 * Validate a tool call with the same zod schema MCP validates with, so REST
 * and the CLI cannot reach a handler with input MCP would have refused.
 * Unknown keys are stripped, as MCP strips them.
 */
export function validateParams(name: string, body: unknown): ValidationResult {
  const tool = toolsByName.get(name);
  if (!tool) return { ok: false, status: 404, error: `Unknown tool: ${name}` };
  // null is how a database row says "none": an absent parameter, not a wrong one.
  const given = body && typeof body === 'object' && !Array.isArray(body)
    ? Object.fromEntries(Object.entries(body).filter(([, v]) => v !== null))
    : (body ?? {});
  const parsed = tool.parameters.safeParse(given);
  if (!parsed.success) {
    return { ok: false, status: 400, error: 'invalid_params', issues: parsed.error.issues };
  }
  return { ok: true, tool, params: parsed.data };
}

export const isToolName = (name: string): name is ToolName => toolsByName.has(name);
