// web_map, Firecrawl's /map: the URLs a site exposes. The fetchers are injected
// (functions.ts passes the routed ones) so this file is pure logic to test.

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
  raw: (url: string) => Promise<{ status: number; body: string }>;
  page: (url: string) => Promise<{ status: number; url: string; html: string }>;
};

/** Sitemap files read at most: an index can name thousands (one per day of a news archive). */
export const MAX_SITEMAPS = 10;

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

export function locsOf(xml: string): { sitemaps: string[]; urls: string[] } {
  const locs = [...xml.matchAll(/<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]]+?)\s*(?:\]\]>)?\s*<\/loc>/gi)].map((m) =>
    m[1]!.replace(/&amp;/g, '&'),
  );
  return /<sitemapindex[\s>]/i.test(xml) ? { sitemaps: locs, urls: [] } : { sitemaps: [], urls: locs };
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
    const queue: string[] = [];
    try {
      const robots = await fetchers.raw(new URL('/robots.txt', root).href);
      if (robots.status < 400) {
        for (const m of robots.body.matchAll(/^\s*sitemap:\s*(\S+)/gim)) queue.push(m[1]!);
      }
    } catch (err) {
      log(`web_map: robots.txt of ${root.host}:`, errMsg(err));
    }
    if (!queue.length) queue.push(new URL('/sitemap.xml', root).href, new URL('/sitemap_index.xml', root).href);
    const seen = new Set<string>();
    while (queue.length && sitemapsRead < MAX_SITEMAPS && found.size < limit) {
      const sm = queue.shift()!;
      if (seen.has(sm) || /\.gz(?:$|\?)/i.test(sm)) continue;
      seen.add(sm);
      try {
        const r = await fetchers.raw(sm);
        if (r.status >= 400 || !/<(?:urlset|sitemapindex)[\s>]/i.test(r.body)) continue;
        sitemapsRead++;
        const { sitemaps, urls } = locsOf(r.body);
        queue.push(...sitemaps);
        for (const u of urls) add(u, sm);
      } catch (err) {
        log(`web_map: sitemap ${sm}:`, errMsg(err));
      }
    }
    if (queue.length && sitemapsRead >= MAX_SITEMAPS) warnings.push(`read the first ${MAX_SITEMAPS} sitemaps only`);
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
