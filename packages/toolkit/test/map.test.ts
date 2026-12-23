// web_map's logic with the fetchers injected: sitemaps, homepage links, ranking.
import { describe, expect, it } from 'vitest';
import { locsOf, mapSite, MAX_SITEMAPS, relevance, sameSite, siteRoot, type MapFetchers } from '../src/map.js';

const urlset = (...locs: string[]) => `<?xml version="1.0"?><urlset>${locs.map((l) => `<url><loc>${l}</loc></url>`).join('')}</urlset>`;
const index = (...locs: string[]) => `<sitemapindex>${locs.map((l) => `<sitemap><loc>${l}</loc></sitemap>`).join('')}</sitemapindex>`;

function fake(raw: Record<string, string>, home?: { status?: number; html: string; url?: string }) {
  const asked: string[] = [];
  const f: MapFetchers = {
    raw: async (u) => {
      asked.push(u);
      return u in raw ? { status: 200, body: raw[u]! } : { status: 404, body: 'not found' };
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
  it('locsOf tells an index from a urlset, CDATA and &amp; included', () => {
    expect(locsOf(index('https://a.it/s1.xml'))).toEqual({ sitemaps: ['https://a.it/s1.xml'], urls: [] });
    expect(locsOf('<urlset><url><loc><![CDATA[https://a.it/?a=1&amp;b=2]]></loc></url></urlset>').urls).toEqual(['https://a.it/?a=1&b=2']);
  });
  it('relevance counts words in the path and the link text, accents folded', () => {
    expect(relevance({ url: 'https://a.it/chi-siamo', title: 'Chi siamo' }, ['chi', 'siamo'])).toBe(2);
    expect(relevance({ url: 'https://a.it/p?id=4', title: 'Società' }, ['societa'])).toBe(1);
  });
});

describe('mapSite', () => {
  it('reads robots.txt sitemaps, follows an index, adds homepage links, and ranks by search', async () => {
    const { f, asked } = fake(
      {
        'https://agenzia.it/robots.txt': 'User-agent: *\nSitemap: https://agenzia.it/index.xml\n',
        'https://agenzia.it/index.xml': index('https://agenzia.it/pages.xml', 'https://agenzia.it/old.xml.gz'),
        'https://agenzia.it/pages.xml': urlset('https://agenzia.it/', 'https://agenzia.it/immobili?page=2', 'https://www.agenzia.it/privacy-policy'),
      },
      {
        html: '<title>Agenzia</title><a href="/contatti#form">Contatti</a><a href="https://facebook.com/x">fb</a><a href="/immobili?page=3">Immobili</a>',
      },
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
    expect(r.sources).toEqual({ sitemaps: 2, homepage: true });
    expect(asked).not.toContain('https://agenzia.it/old.xml.gz');
    expect(r.warning).toBeUndefined();
  });

  it('falls back to /sitemap.xml without robots.txt, and keeps query strings when asked', async () => {
    const { f } = fake({ 'https://a.it/sitemap.xml': urlset('https://a.it/x?id=1', 'https://a.it/x?id=2') });
    const r = await mapSite({ url: 'a.it', sitemap: 'only', ignore_query_parameters: false }, f);
    expect(r.links.map((l) => l.url)).toEqual(['https://a.it/x?id=1', 'https://a.it/x?id=2']);
    expect(r.sources).toEqual({ sitemaps: 1, homepage: false });
  });

  it('skip reads the homepage alone; a failing homepage is a warning, not a throw', async () => {
    const { f, asked } = fake({ 'https://a.it/sitemap.xml': urlset('https://a.it/s') });
    const r = await mapSite({ url: 'https://a.it', sitemap: 'skip' }, f);
    expect(asked).toEqual(['page https://a.it/']);
    expect(r.links).toEqual([]);
    expect(r.warning).toMatch(/homepage failed: down/);
    const blocked = await mapSite({ url: 'a.it', sitemap: 'skip' }, fake({}, { status: 403, html: 'no' }).f);
    expect(blocked.warning).toBe('homepage answered HTTP 403');
  });

  it('subdomains are dropped when excluded; limit and the sitemap cap hold', async () => {
    const many = Object.fromEntries(
      Array.from({ length: MAX_SITEMAPS + 3 }, (_, i) => [`https://a.it/s${i}.xml`, urlset(`https://a.it/p${i}`, `https://blog.a.it/p${i}`)]),
    );
    const { f } = fake({
      'https://a.it/robots.txt': Object.keys(many).map((k) => `Sitemap: ${k}`).join('\n'),
      ...many,
    });
    const r = await mapSite({ url: 'a.it', sitemap: 'only', include_subdomains: false }, f);
    expect(r.sources.sitemaps).toBe(MAX_SITEMAPS);
    expect(r.links.every((l) => l.url.startsWith('https://a.it/'))).toBe(true);
    expect(r.warning).toMatch(/first 10 sitemaps/);
    const capped = await mapSite({ url: 'a.it', sitemap: 'only', limit: 3 }, f);
    expect(capped.links).toHaveLength(3);
  });

  it('a non-XML answer at the sitemap URL (an HTML 200) is not a sitemap', async () => {
    const { f } = fake({ 'https://a.it/sitemap.xml': '<html>home</html>' }, { html: '<a href="/x">x</a>' });
    const r = await mapSite({ url: 'a.it' }, f);
    expect(r.sources.sitemaps).toBe(0);
    expect(r.links.map((l) => l.url)).toEqual(['https://a.it/', 'https://a.it/x']);
  });
});
