// Yahoo web search, fetched by our own stealth browser rather than SearXNG.
//
// Why Yahoo, and why not through SearXNG (measured 2026-10-12 from this
// deployment, `site:linkedin.com/in "Eddie Bauer"`):
//
//   google   SearXNG: "access denied"; direct: a JS-required shell, or /sorry 429
//   brave    429 on every request, through the proxy or not
//   bing     answers, but ignores `site:` for brand queries (0 profiles)
//   mojeek, ecosia, duckduckgo   403 / 202 challenge
//   yahoo    raw HTTP: 500 (as Chrome: 200, see fetchYahoo).  Stealth browser: 200, 7 profiles a page, page 2
//            returns new people, and role words narrow it as asked
//
// So Yahoo has to go through Scrapling's stealth browser (Patchright Chromium on
// the US residential exit). Each result also carries LinkedIn's own facts
// ("Works For", "Location", "Occupation"), which are rewritten into the
// "Experience: X · Location: Y" snippet shape Google used, so consumers that
// parse employer and location from snippets keep working unchanged.
import domino from '@mixmark-io/domino';
import { camoufoxRender, camoufoxSession } from './camoufox.js';
import { log } from './log.js';
import { scraplingFetch, scraplingStatic } from './scrapling.js';

export type YahooResult = { url: string; title: string; content: string; engine: 'yahoo'; engines: ['yahoo'] };

export class YahooError extends Error {}

const RESULTS_PER_PAGE = 10;

export function yahooSearchUrl(query: string, page = 1): string {
  const params = new URLSearchParams({ p: query, n: String(RESULTS_PER_PAGE) });
  if (page > 1) params.set('b', String((page - 1) * RESULTS_PER_PAGE + 1));
  return `https://search.yahoo.com/search?${params}`;
}

/** Yahoo wraps some result links as r.search.yahoo.com/.../RU=<encoded url>/RK=... */
export function unwrapYahooLink(href: string): string {
  const m = href.match(/\/RU=([^/]+)\//);
  if (!m) return href;
  try {
    return decodeURIComponent(m[1]!);
  } catch {
    return href;
  }
}

const text = (el: { textContent: string | null } | null | undefined) =>
  (el?.textContent ?? '').replace(/\s+/g, ' ').trim();

// Yahoo's labels → the snippet vocabulary consumers already parse.
const FACT_LABELS: Record<string, string> = {
  'works for': 'Experience',
  occupation: 'Occupation',
  education: 'Education',
  location: 'Location',
};

export function parseYahooSerp(html: string): YahooResult[] {
  const doc = domino.createDocument(html);
  const out: YahooResult[] = [];
  const seen = new Set<string>();
  for (const block of Array.from(doc.querySelectorAll('div.algo')) as Element[]) {
    const link = block.querySelector('.compTitle a[href]');
    const href = link?.getAttribute('href');
    if (!href) continue;
    const url = unwrapYahooLink(href);
    if (!/^https?:\/\//.test(url) || seen.has(url)) continue;
    // The title sits in an <h3>; the <a> also holds the favicon and breadcrumb.
    const title = text(block.querySelector('h3')) || text(link);
    if (!title) continue;
    const snippet = text(block.querySelector('.compText'));
    const facts: string[] = [];
    let connections: string | null = null;
    for (const li of Array.from(block.querySelectorAll('.compInfo li')) as Element[]) {
      const label = text(li.querySelector('label')).replace(/:$/, '').toLowerCase();
      const value = text(li).replace(/^[^:]*:\s*/, '');
      if (!value) continue;
      if (label === 'connections') connections = value;
      else if (FACT_LABELS[label]) facts.push(`${FACT_LABELS[label]}: ${value}`);
    }
    if (connections) facts.push(`${connections} connections`);
    const content = [facts.join(' · '), snippet].filter(Boolean).join(' · ');
    seen.add(url);
    out.push({ url, title, content, engine: 'yahoo', engines: ['yahoo'] });
  }
  return out;
}

/** One results page as HTML: a status and the document. */
type SerpPage = { status: number; html: string };

/** A real results page is titled "<query> - Yahoo Search Results", empty or not (an empty
 *  one shows only related searches). A 200 without that title is an interstitial or a
 *  changed page, not an empty answer. */
function serpResults(res: SerpPage): YahooResult[] {
  if (res.status !== 200) throw new YahooError(`HTTP ${res.status}`);
  const results = parseYahooSerp(res.html);
  if (results.length === 0 && !/<title>[^<]*Yahoo Search Results/i.test(res.html)) {
    throw new YahooError('no result blocks on the page (layout changed or interstitial)');
  }
  return results;
}

/** Plain GETs tried before a browser is opened, each from a new address. */
const PLAIN_TRIES = 2;

// The page as a plain GET that looks like Chrome, then in a browser. Measured 2026-12-24
// through a rotating residential proxy: 50 of 50 searches, 6 at a time, 2.6 s and 65 KB
// each, where a browser moves megabytes. A new address per search is also what keeps
// Yahoo answering: one address was refused after 2 (datacenter) to 9 (VPN) searches.
export async function fetchYahoo(query: string, page = 1): Promise<YahooResult[]> {
  const url = yahooSearchUrl(query, page);
  const errors: string[] = [];
  const failed = (how: string, err: unknown) => {
    errors.push(`${how}: ${(err as Error).message}`);
    log(`yahoo: ${errors.at(-1)}`);
  };
  for (let i = 0; i < PLAIN_TRIES; i++) {
    try {
      return serpResults(await scraplingStatic({ url, mode: 'stealth', timeoutMs: 12_000 }));
    } catch (err) {
      failed('plain', err);
      if (!(err instanceof YahooError)) break; // the sidecar or the proxy: a new address will not help
    }
  }
  const browsers: [string, () => Promise<SerpPage>][] = [
    ['scrapling', () => scraplingFetch({ url, mode: 'stealth', timeoutMs: 40_000, waitMs: 500 })],
    // Without this one, a Scrapling outage was every search failing (2.5 h on 2026-12-24).
    ['camoufox', () => camoufoxRender({ url, timeoutMs: 40_000, waitMs: 500 })],
  ];
  for (const [how, open] of browsers) {
    try {
      return serpResults(await open());
    } catch (err) {
      failed(how, err);
    }
  }
  throw new YahooError(`yahoo: ${errors.join('; ')}`);
}

// `yahoo-it`: the same page through the exits named in SEARCH_EXITS, in order, each in a few
// named Camoufox sessions kept warm between searches. "default" is `yahoo` itself. A flat-fee
// exit goes first and the per-GB one takes over by itself: an exit that says it is unavailable
// is skipped until its time is up. Unset: the default exit only.
export const SEARCH_SESSIONS = 3;
const DEFAULT_EXIT = 'default';
const busy: Promise<unknown>[] = Array.from({ length: SEARCH_SESSIONS }, () => Promise.resolve());
const pausedUntil = new Map<string, number>();
let next = 0;

/** Run `fn` on one of the sessions, one search per session at a time (a session is one page). */
function onSession<T>(fn: (i: number) => Promise<T>): Promise<T> {
  const i = next++ % SEARCH_SESSIONS;
  const run = busy[i]!.then(() => fn(i));
  busy[i] = run.catch(() => undefined);
  return run;
}

export function searchExits(): string[] {
  const names = (process.env.SEARCH_EXITS ?? '').split(',').map((s) => s.trim()).filter(Boolean);
  return names.length ? names : [DEFAULT_EXIT];
}

async function fetchYahooVia(exit: string, url: string): Promise<SerpPage> {
  return onSession(async (i) => {
    // The one before in the queue may just have found the exit unavailable.
    if ((pausedUntil.get(exit) ?? 0) > Date.now()) throw new YahooError(`yahoo-it: exit ${exit} is unavailable`);
    const r = await camoufoxSession({
      session: `yahoo-it-${exit}-${i}`,
      proxy: exit,
      timeout_ms: 45_000,
      steps: [
        { action: 'goto', url, wait_until: 'domcontentloaded' },
        { action: 'eval', js: '() => document.documentElement.outerHTML' },
      ],
    });
    if (r.retry_after_s) pausedUntil.set(exit, Date.now() + r.retry_after_s * 1000);
    const goto = r.results[0], html = r.results[1];
    if (r.error || !goto?.ok || !html?.ok) throw new YahooError(`yahoo-it: ${r.error ?? goto?.error ?? html?.error ?? 'session failed'}`);
    return { status: (goto.value as { status?: number })?.status ?? 0, html: String(html.value ?? '') };
  });
}

export async function fetchYahooItaly(query: string, page = 1): Promise<YahooResult[]> {
  const errors: string[] = [];
  for (const exit of searchExits()) {
    if ((pausedUntil.get(exit) ?? 0) > Date.now()) {
      errors.push(`${exit}: unavailable`);
      continue;
    }
    try {
      return exit === DEFAULT_EXIT ? await fetchYahoo(query, page) : serpResults(await fetchYahooVia(exit, yahooSearchUrl(query, page)));
    } catch (e) {
      errors.push(`${exit}: ${(e as Error).message}`);
    }
  }
  throw new YahooError(`yahoo-it: no exit answered (${errors.join('; ')})`);
}
