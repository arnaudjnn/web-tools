// web_map's logic with the fetchers injected: sitemap URLs (the sidecar's) and
// homepage links merged, filtered to the site, ranked by search.
import { describe, expect, it } from 'vitest';
import { mapSite, relevance, sameSite, siteRoot, type MapFetchers } from '../src/map.js';

function fake(sitemapUrls: string[] | Error, home?: { status?: number; html: string; url?: string }, truncated = false) {
  const asked: string[] = [];
  const f: MapFetchers = {
    sitemaps: async (root, limit) => {
      asked.push(`sitemaps ${root} ${limit}`);
      if (sitemapUrls instanceof Error) throw sitemapUrls;
      return { urls: sitemapUrls, sitemaps_read: sitemapUrls.length ? 1 : 0, truncated };
    },
    page: async (u) => {
      asked.push(`page ${u}`);
      if (!home) throw new Error('down');
      return { status: home.status ?? 200, url: home.url ?? u, html: home.html };
    },
  };
  return { f, asked };
}

describe('helpers', () => {
  it('siteRoot takes a bare domain or a URL', () => {
    expect(siteRoot('agenzia.it').href).toBe('https://agenzia.it/');
    expect(siteRoot('http://www.agenzia.it/chi-siamo?x=1').href).toBe('http://www.agenzia.it/');
    expect(() => siteRoot('ftp://agenzia.it')).toThrow(/not a web URL/);
  });
  it('sameSite ignores www and allows subdomains only when asked', () => {
    expect(sameSite('www.agenzia.it', 'agenzia.it', false)).toBe(true);
    expect(sameSite('blog.agenzia.it', 'www.agenzia.it', true)).toBe(true);
    expect(sameSite('blog.agenzia.it', 'agenzia.it', false)).toBe(false);
    expect(sameSite('notagenzia.it', 'agenzia.it', true)).toBe(false);
  });
  it('relevance counts words in the path and the link text, accents folded', () => {
    expect(relevance({ url: 'https://a.it/chi-siamo', title: 'Chi siamo' }, ['chi', 'siamo'])).toBe(2);
    expect(relevance({ url: 'https://a.it/p?id=4', title: 'Società' }, ['societa'])).toBe(1);
  });
});

describe('mapSite', () => {
  it('merges sitemap URLs and homepage links, drops other sites, and ranks by search', async () => {
    const { f, asked } = fake(
      ['https://agenzia.it/', 'https://agenzia.it/immobili?page=2', 'https://www.agenzia.it/privacy-policy', 'https://other.it/x'],
      { html: '<title>Agenzia</title><a href="/contatti#form">Contatti</a><a href="https://facebook.com/x">fb</a><a href="/immobili?page=3">Immobili</a>' },
    );
    const r = await mapSite({ url: 'agenzia.it', search: 'contatti privacy' }, f);
    // Equal scores keep site order: the sitemap's links come before the homepage's.
    expect(r.links.map((l) => l.url)).toEqual([
      'https://www.agenzia.it/privacy-policy',
      'https://agenzia.it/contatti',
      'https://agenzia.it/',
      'https://agenzia.it/immobili',
    ]);
    expect(r.links[1]).toEqual({ url: 'https://agenzia.it/contatti', title: 'Contatti' });
    expect(r.links[2]).toEqual({ url: 'https://agenzia.it/', title: 'Agenzia' });
    expect(r.sources).toEqual({ sitemaps: 1, homepage: true });
    expect(asked).toEqual(['sitemaps https://agenzia.it/ 5000', 'page https://agenzia.it/']);
    expect(r.warning).toBeUndefined();
  });

  it('only reads the sitemaps alone and keeps query strings when asked; truncation is a warning', async () => {
    const { f, asked } = fake(['https://a.it/x?id=1', 'https://a.it/x?id=2'], undefined, true);
    const r = await mapSite({ url: 'a.it', sitemap: 'only', ignore_query_parameters: false, limit: 7 }, f);
    expect(r.links.map((l) => l.url)).toEqual(['https://a.it/x?id=1', 'https://a.it/x?id=2']);
    expect(asked).toEqual(['sitemaps https://a.it/ 7']);
    expect(r.warning).toMatch(/truncated/);
  });

  it('skip reads the homepage alone; a failing homepage or sidecar is a warning, not a throw', async () => {
    const { f, asked } = fake(['https://a.it/s']);
    const r = await mapSite({ url: 'https://a.it', sitemap: 'skip' }, f);
    expect(asked).toEqual(['page https://a.it/']);
    expect(r.links).toEqual([]);
    expect(r.warning).toMatch(/homepage failed: down/);
    const blocked = await mapSite({ url: 'a.it', sitemap: 'skip' }, fake([], { status: 403, html: 'no' }).f);
    expect(blocked.warning).toBe('homepage answered HTTP 403');
    const down = await mapSite({ url: 'a.it' }, fake(new Error('scrapling down'), { html: '<a href="/x">x</a>' }).f);
    expect(down.links.map((l) => l.url)).toEqual(['https://a.it/', 'https://a.it/x']);
    expect(down.warning).toMatch(/sitemaps failed: scrapling down/);
  });

  it('subdomains are dropped when excluded, and limit holds', async () => {
    const urls = Array.from({ length: 6 }, (_, i) => (i % 2 ? `https://blog.a.it/p${i}` : `https://a.it/p${i}`));
    const r = await mapSite({ url: 'a.it', sitemap: 'only', include_subdomains: false }, fake(urls).f);
    expect(r.links.every((l) => l.url.startsWith('https://a.it/'))).toBe(true);
    expect((await mapSite({ url: 'a.it', sitemap: 'only', limit: 2 }, fake(urls).f)).links).toHaveLength(2);
  });
});
