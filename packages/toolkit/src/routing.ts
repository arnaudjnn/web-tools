// Which backend serves a URL. Decided here, never asked of the caller.
//
//   scrapling  Patchright Chromium. Fast mode leaves on this deployment's own IP;
//              stealth mode, for the few hosts that need it, on its proxy.
//   camoufox   Firefox, always on the deployment's proxy (its default exit), with
//              the locale and timezone of that exit.
//
// Two kinds of host go to Camoufox:
//
//   CAMOUFOX_ONLY   measured: Scrapling cannot read them at all.
//   CAMOUFOX_HOSTS  the deployment's own list (an environment variable): sites that
//                   may want the visitor its proxy provides, e.g. ".it" with an
//                   Italian exit. A page read still tries a direct browser first
//                   (`directFirst`): a proxy is slower, often paid per GB, and
//                   needed by few sites. Measured 2026-12-24 on 18 Italian ones:
//                   all 18 answered the deployment's own IP.
import { Config } from './config.js';

export type Backend = 'scrapling' | 'camoufox';

/**
 * trustpilot.com (measured 2026-09-27): Scrapling fast answers with the 970-byte
 * challenge interstitial, and escalating into the managed-Turnstile solve loop
 * wedged the whole worker for minutes (hence NEVER_ESCALATE_HOSTS in app.py).
 * Camoufox renders the full page, but only with a forced wait: the review list
 * hydrates well after load.
 */
const CAMOUFOX_ONLY = ['trustpilot.com'];

/** A comma-separated host list: "example.com" (and its subdomains) or ".it" (a suffix). */
export function parseHosts(list: string | undefined): string[] {
  return (list ?? '').split(',').map((h) => h.trim().toLowerCase()).filter(Boolean);
}

const CAMOUFOX_HOSTS = parseHosts(Config.camoufox.hosts);

/** Whether the URL's host is in the list. Hosts only: never the path, the port or a longer TLD. */
export function matchesHost(url: string, patterns: readonly string[]): boolean {
  let host: string;
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch {
    return false;
  }
  return patterns.some((p) => host === p || host.endsWith(p.startsWith('.') ? p : `.${p}`));
}

/**
 * A settle time this host NEEDS, whatever the caller asked for: the measured
 * minimum for content that hydrates long after load. Undefined for ordinary hosts.
 */
export function forcedWaitMs(url: string): number | undefined {
  return matchesHost(url, CAMOUFOX_ONLY) ? 20_000 : undefined;
}

/**
 * The fetcher for a URL. Only the *service*: whether Scrapling uses its proxy or
 * solves a challenge is the sidecar's own call, and a second table here would have
 * to be kept in agreement with it.
 */
export function pickBackend(url: string): Backend {
  return matchesHost(url, CAMOUFOX_ONLY) || matchesHost(url, CAMOUFOX_HOSTS) ? 'camoufox' : 'scrapling';
}

/** A Camoufox host worth one direct browser attempt before the proxy. */
export function directFirst(url: string): boolean {
  return matchesHost(url, CAMOUFOX_HOSTS) && !matchesHost(url, CAMOUFOX_ONLY);
}
