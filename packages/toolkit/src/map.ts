// web_map, Firecrawl's /map: the URLs a site exposes. The sitemaps are read by the
// Scrapling sidecar's /sitemap (Scrapling's SitemapSpider parsing, protego for
// robots.txt, concurrent, off the browser slot); the homepage by the routed
// fetcher. This file merges, filters and ranks; the fetchers are injected so it is
// pure logic to test.

import domino from '@mixmark-io/domino';
import { errMsg, log } from './log.js';
import { MAX_MAP_LINKS } from './schemas.js';

export type MapParams = {
  url: string;
  search?: string;
  sitemap?: 'skip' | 'include' | 'only';
  include_subdomains?: boolean;
  ignore_query_parameters?: boolean;
  limit?: number;
};
export type MapLink = { url: string; title?: string };
export type MapResult = { url: string; links: MapLink[]; sources: { sitemaps: number; homepage: boolean }; warning?: string };
export type MapFetchers = {
  sitemaps: (root: string, limit: number) => Promise<{ urls: string[]; sitemaps_read: number; truncated: boolean }>;
  page: (url: string) => Promise<{ status: number; url: string; html: string }>;
};

/** "example.com", "www.example.com/x" or a URL → the site's root URL. */
export function siteRoot(input: string): URL {
  const s = input.trim();
  const u = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(s) ? s : `https://${s}`);
  if (!/^https?:$/.test(u.protocol)) throw new Error(`not a web URL: ${input}`);
  return new URL(`${u.protocol}//${u.host}/`);
}

const bareHost = (h: string) => h.toLowerCase().replace(/^www\./, '');

/** Same site: the host itself (www or not), or a subdomain of it when allowed. */
export function sameSite(host: string, site: string, subdomains: boolean): boolean {
  const h = bareHost(host);
  const s = bareHost(site);
  return h === s || (subdomains && h.endsWith(`.${s}`));
}

const fold = (s: string) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

/** How many of the search words the link's URL and text contain. */
export function relevance(link: MapLink, words: string[]): number {
  let hay: string;
  try {
    hay = fold(`${decodeURIComponent(new URL(link.url).pathname)} ${link.title ?? ''}`);
  } catch {
    hay = fold(`${link.url} ${link.title ?? ''}`);
  }
  hay = hay.replace(/[-_/.]+/g, ' ');
  return words.filter((w) => hay.includes(w)).length;
}

export async function mapSite(params: MapParams, fetchers: MapFetchers): Promise<MapResult> {
  const root = siteRoot(params.url);
  const mode = params.sitemap ?? 'include';
  const subdomains = params.include_subdomains ?? true;
  const noQuery = params.ignore_query_parameters ?? true;
  const limit = Math.min(params.limit ?? MAX_MAP_LINKS, MAX_MAP_LINKS);
  const found = new Map<string, MapLink>();
  const warnings: string[] = [];

  const add = (href: string, base: string, title?: string) => {
    let u: URL;
    try {
      u = new URL(href.trim(), base);
    } catch {
      return;
    }
    if (!/^https?:$/.test(u.protocol) || !sameSite(u.hostname, root.hostname, subdomains)) return;
    u.hash = '';
    if (noQuery) u.search = '';
    const key = u.href;
    const t = title?.replace(/\s+/g, ' ').trim();
    const prev = found.get(key);
    if (!prev) found.set(key, t ? { url: key, title: t } : { url: key });
    else if (!prev.title && t) prev.title = t;
  };

  let sitemapsRead = 0;
  if (mode !== 'skip') {
    try {
      const sm = await fetchers.sitemaps(root.href, limit);
      sitemapsRead = sm.sitemaps_read;
      for (const u of sm.urls) add(u, root.href);
      if (sm.truncated) warnings.push('sitemaps truncated (file, link or time cap)');
    } catch (err) {
      log(`web_map: sitemaps of ${root.host}:`, errMsg(err));
      warnings.push(`sitemaps failed: ${errMsg(err)}`);
    }
  }

  let homepage = false;
  if (mode !== 'only') {
    try {
      const p = await fetchers.page(root.href);
      if (p.status < 400 && p.html) {
        homepage = true;
        const doc = domino.createDocument(p.html, true);
        const baseHref = doc.querySelector('base[href]')?.getAttribute('href');
        const base = baseHref ? new URL(baseHref, p.url).href : p.url;
        add(p.url, p.url, doc.querySelector('title')?.textContent ?? undefined);
        for (const a of Array.from(doc.querySelectorAll('a[href]'))) {
          add(a.getAttribute('href') ?? '', base, a.textContent || a.getAttribute('title') || undefined);
        }
      } else {
        warnings.push(`homepage answered HTTP ${p.status}`);
      }
    } catch (err) {
      warnings.push(`homepage failed: ${errMsg(err)}`);
    }
  }

  let links = [...found.values()];
  const words = fold(params.search ?? '').split(/\s+/).filter((w) => w.length > 1);
  if (words.length) {
    const scored = links.map((l, i) => ({ l, i, s: relevance(l, words) }));
    scored.sort((a, b) => b.s - a.s || a.i - b.i);
    links = scored.map((x) => x.l);
  }
  return {
    url: root.href,
    links: links.slice(0, limit),
    sources: { sitemaps: sitemapsRead, homepage },
    ...(warnings.length ? { warning: warnings.join('; ') } : {}),
  };
}
