// Static-first fetching (Firecrawl's engine waterfall, first rung): one plain GET
// through the Scrapling sidecar's /static (Scrapling's AsyncFetcher, curl_cffi with
// Chrome's fingerprint, off the browser slots), and a browser only when that answer
// is not the page. Used where the caller wants what the HTML says, not what a script
// draws: web_fetch / web_crawl with `formats`, and web_map's homepage.
//
// "Not the page", the only reasons to pay for a browser:
//   - an error status or a challenge interstitial (the sidecar's looks_like_challenge);
//   - a shell: almost no readable text (an SPA root, a "please enable JavaScript").
// A site that does not exist (no DNS) is not retried in a browser: it cannot do better.

export type StaticPage = { status: number; url: string; html: string; size: number; challenged: boolean };

/** Readable characters below which a 2xx page is a script's shell, not content. */
export const MIN_STATIC_TEXT = 400;

/** The visible text of an HTML document, roughly: no scripts, styles or tags. */
export function visibleText(html: string): string {
  return html
    .replace(/<(script|style|noscript|template|svg)\b[\s\S]*?<\/\1\s*>/gi, ' ')
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&[a-z#0-9]+;/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

/** Whether a static answer is the page itself, so no browser is needed. */
export function staticUsable(p: StaticPage): boolean {
  if (p.status < 200 || p.status >= 400 || p.challenged || !p.html) return false;
  return visibleText(p.html).length >= MIN_STATIC_TEXT;
}

/** The host does not resolve: a browser on any exit gets the same answer. */
export function isDeadSite(message: string): boolean {
  return /could not resolve host|name or service not known|nodename nor servname|getaddrinfo|NXDOMAIN/i.test(message);
}
