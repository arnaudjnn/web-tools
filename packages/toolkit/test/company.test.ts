// web_company_site: the query, the candidates, reading a site, and the match rules (company.ts),
// with the search and the fetcher injected; then the tool and web_search's formats end to end.
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  bareVat,
  candidateDomain,
  companyQueries,
  contactPages,
  findCompanySite,
  ownVat,
  tradingName,
  type CompanyFetchers,
} from '../src/company.js';
import { functionMap } from '../src/functions.js';
import { fakeSidecars } from './sidecars.js';

// checksum-valid Italian VAT numbers
const VAT = '00488410010';
const OTHER = '00743110157';
const THIRD = '06363391001';

const pad = 'Case in vendita e in affitto nel centro storico, valutazioni gratuite. '.repeat(10);
const html = (body: string, links: string[] = []) =>
  `<html><body><p>${pad}</p>${links.map((l) => `<a href="${l}">${l}</a>`).join('')}<footer>${body}</footer></body></html>`;

/** Fetchers over a fixed web: url → html (or an Error to throw). */
function web(pages: Record<string, string | Error>, results: Record<string, string[] | Error>): CompanyFetchers & { fetched: string[]; searched: string[] } {
  const fetched: string[] = [], searched: string[] = [];
  return {
    fetched,
    searched,
    search: async (query, engines) => {
      searched.push(`${engines ?? 'default'}: ${query}`);
      const r = results[query];
      if (r instanceof Error) throw r;
      // a result's snippet shows the number when the query is the number
      return (r ?? []).map((url) => ({ url, title: url, description: query.startsWith('"') ? `P.IVA ${query.replace(/"/g, '')}` : '' }));
    },
    page: async (url) => {
      fetched.push(url);
      const p = pages[url];
      if (p instanceof Error) throw p;
      if (p === undefined) return { status: 404, url, html: '' };
      return { status: 200, url, html: p };
    },
    sitemapPages: async () => [],
  };
}

describe('tradingName', () => {
  it('drops the legal form and the owner', () => {
    expect(tradingName('AGENZIA IMMOBILIARE IL TIMONE S.N.C. DI MAURO CORDANO & C.')).toBe('AGENZIA IMMOBILIARE IL TIMONE');
    expect(tradingName("STUDIO CASA FOCUS SOCIETA' A RESPONSABILITA' LIMITATA SEMPLIFICATA")).toBe('STUDIO CASA FOCUS');
    expect(tradingName('FARECASA S.R.L. IN LIQUIDAZIONE')).toBe('FARECASA');
    expect(tradingName('FANT4STIC SAS DI LO CASCIO MATTEO E CO.')).toBe('FANT4STIC');
    expect(tradingName('NANI IMMOBILIARE DI NANI CARLO')).toBe('NANI IMMOBILIARE');
    expect(tradingName('VENALIA IMMOBILI S.R.L.')).toBe('VENALIA IMMOBILI');
    expect(tradingName('IRONCASA 1 SRL')).toBe('IRONCASA 1');
    expect(tradingName('AFFARI IMMOBILIARI E SERVIZI S.R.L. SEMPLIFICATA')).toBe('AFFARI IMMOBILIARI E SERVIZI');
    expect(tradingName('CASA MIA S.R.L.S.')).toBe('CASA MIA');
  });
  it("a professional's practice keeps the person's name", () => {
    expect(tradingName('STUDIO LEGALE DI MARIO ROSSI')).toBe('STUDIO LEGALE DI MARIO ROSSI');
    expect(tradingName('STUDIO DI ARCHITETTURA ROSSI')).toBe('STUDIO DI ARCHITETTURA ROSSI');
    expect(tradingName('geometra Di Stefano Mario')).toBe('geometra Di Stefano Mario');
    expect(tradingName('avvocato MARIO DI STEFANO')).toBe('avvocato MARIO DI STEFANO');
    expect(tradingName('STUDIO TECNICO DI ROSSI MARIO S.A.S.')).toBe('STUDIO TECNICO DI ROSSI MARIO');
    expect(tradingName('STUDIO CASA DI ROSSI MARIO')).toBe('STUDIO CASA');
  });
  it('a name that is only a legal form stays as given', () => {
    expect(tradingName('S.R.L.')).toBe('S.R.L.');
  });
});

describe('companyQueries', () => {
  it('the quoted number, then the name and town on yahoo, then name + number', () => {
    expect(companyQueries({ name: 'NANI IMMOBILIARE DI NANI CARLO', city: 'PIACENZA', vat: `IT${VAT}` })).toEqual([
      { query: `"${VAT}"`, engines: 'yahoo-it', vatQuery: VAT },
      { query: `"${VAT}"`, engines: undefined, vatQuery: VAT },
      { query: 'NANI IMMOBILIARE PIACENZA', engines: 'yahoo-it' },
      { query: `NANI IMMOBILIARE partita iva ${VAT}`, engines: 'yahoo-it' },
    ]);
  });
  it('`by` picks the searches', () => {
    const p = { name: 'FARECASA S.R.L.', vat: VAT };
    expect(companyQueries({ ...p, by: ['vat'] }).map((q) => q.engines)).toEqual(['yahoo-it', undefined]);
    expect(companyQueries({ ...p, by: ['vat'], engines: 'google' })).toEqual([{ query: `"${VAT}"`, engines: 'google', vatQuery: VAT }]);
    expect(companyQueries({ ...p, by: ['name'] }).map((q) => q.engines)).toEqual(['yahoo-it', 'yahoo-it']);
  });
  it('without a number only the name; engines override every query', () => {
    expect(companyQueries({ name: 'FARECASA S.R.L.', engines: 'bing' })).toEqual([{ query: 'FARECASA', engines: 'bing' }]);
  });
  it('bareVat', () => {
    expect(bareVat('IT 00488410010')).toBe(VAT);
    expect(bareVat('00488410010')).toBe(VAT);
    expect(bareVat('no')).toBeUndefined();
  });
});

describe('candidateDomain', () => {
  it('the registrable domain; shared sites are none', () => {
    expect(candidateDomain('https://www.naniimmobiliare.it/chi-siamo')).toBe('naniimmobiliare.it');
    expect(candidateDomain('https://agenzia.example.co.uk/x')).toBe('example.co.uk');
    expect(candidateDomain('https://www.immobiliare.it/agenzie/1')).toBeNull();
    expect(candidateDomain('https://it.linkedin.com/company/x')).toBeNull();
    expect(candidateDomain('https://www.facebook.it/x')).toBeNull();
    expect(candidateDomain('https://www.ufficiocamerale.it/123/x')).toBeNull();
    expect(candidateDomain('mailto:x@y.it')).toBeNull();
  });
});

describe('contactPages', () => {
  it('own links only, contact first, then legal, privacy, about', () => {
    const links = ['https://a.it/chi-siamo', 'https://a.it/privacy', 'https://other.it/contatti', 'https://www.a.it/contatti', 'https://a.it/immobili'];
    expect(contactPages(links, 'a.it')).toEqual(['https://www.a.it/contatti', 'https://a.it/privacy', 'https://a.it/chi-siamo']);
  });
});

describe('ownVat', () => {
  const v = (number: string, context: string) => ({ value: `IT${number}`, country: 'IT', number, context, url: 'https://a.it/' });
  it('the number asked for, printed as the site\'s own', () => {
    expect(ownVat({ domain: 'a.it', vatNumbers: [v(VAT, `Agenzia Timone P.IVA ${VAT}`)] }, VAT)?.number).toBe(VAT);
  });
  it('not in a web designer\'s credit', () => {
    expect(ownVat({ domain: 'a.it', vatNumbers: [v(VAT, `Realizzato da WebStudio P.IVA ${VAT}`)] }, VAT)).toBeUndefined();
  });
  it('not beside another domain\'s address; a free mailbox names no one', () => {
    expect(ownVat({ domain: 'silver.bo.it', vatNumbers: [v(VAT, `0533 327410 info@agenziacontinental.it P.IVA ${VAT}`)] }, VAT)).toBeUndefined();
    expect(ownVat({ domain: 'agenziacontinental.it', vatNumbers: [v(VAT, `info@agenziacontinental.it P.IVA ${VAT}`)] }, VAT)?.number).toBe(VAT);
    expect(ownVat({ domain: 'immobiliarelunetto.it', vatNumbers: [v(VAT, `immobiliare.lunetto@gmail.com P.IVA ${VAT}`)] }, VAT)?.number).toBe(VAT);
  });
  it('not on a site listing more than 3 businesses', () => {
    const many = [VAT, OTHER, THIRD, '00000000001'].map((n) => v(n, `P.IVA ${n}`));
    expect(ownVat({ domain: 'a.it', vatNumbers: many }, VAT)).toBeUndefined();
  });
});

describe('findCompanySite', () => {
  it('stops at the first site printing the number, reading its contact page when the homepage does not', async () => {
    const f = web(
      {
        'https://www.immobiliaretimone.it/': html('Benvenuti', ['https://www.immobiliaretimone.it/contatti']),
        'https://www.immobiliaretimone.it/contatti': html(`Il Timone snc P.IVA ${VAT} info@immobiliaretimone.it tel. +39 0185 123456`),
        'https://altro.it/': html(`P.IVA ${OTHER}`),
      },
      { 'AGENZIA IL TIMONE RAPALLO': ['https://www.idealista.it/x', 'https://www.immobiliaretimone.it/', 'https://altro.it/'] },
    );
    const r = await findCompanySite({ name: 'AGENZIA IL TIMONE S.N.C. DI MAURO CORDANO & C.', vat: VAT, city: 'RAPALLO', by: ['name'] }, f);
    expect(r.match).toMatchObject({
      domain: 'immobiliaretimone.it',
      url: 'https://www.immobiliaretimone.it/contatti',
      rank: 2,
      query: 'AGENZIA IL TIMONE RAPALLO',
      vatNumber: { value: `IT${VAT}` },
      emails: ['info@immobiliaretimone.it'],
    });
    expect(r.match!.phoneNumbers).toEqual(['+390185123456']);
    // one search was enough; the portal was never read
    expect(f.searched).toEqual(['yahoo-it: AGENZIA IL TIMONE RAPALLO']);
    expect(f.fetched).not.toContain('https://www.idealista.it/');
    expect(r.candidates.map((c) => [c.domain, c.matches])).toEqual([['immobiliaretimone.it', true], ['altro.it', false]]);
    expect(r.queries).toEqual([{ query: 'AGENZIA IL TIMONE RAPALLO', engines: 'yahoo-it', results: 3 }]);
  });

  it('a failed engine is reported and the next query runs', async () => {
    const f = web(
      { 'https://timone.it/': html(`Timone P.IVA ${VAT}`) },
      { [`"${VAT}"`]: new Error('searxng: HTTP 500'), 'TIMONE': ['https://timone.it/'] },
    );
    const r = await findCompanySite({ name: 'TIMONE S.R.L.', vat: VAT }, f);
    expect(r.queries[0]).toMatchObject({ query: `"${VAT}"`, results: 0, error: 'searxng: HTTP 500' });
    expect(r.match?.domain).toBe('timone.it');
    expect(r.match?.query).toBe('TIMONE');
  });

  it('no match without a number, or when no site prints it; dead sites are unreachable', async () => {
    const pages = { 'https://timone.it/': html(`Timone P.IVA ${OTHER}`), 'https://dead.it/': new Error('/static 502 Could not resolve host: dead.it') };
    const results = { 'TIMONE': ['https://dead.it/', 'https://timone.it/'] };
    const none = await findCompanySite({ name: 'TIMONE S.R.L.' }, web(pages, results));
    expect(none.match).toBeNull();
    expect(none.candidates.map((c) => [c.domain, c.status])).toEqual([['dead.it', 'unreachable'], ['timone.it', 'read']]);
    expect(none.candidates[1]!.vatNumbers!.map((v) => v.number)).toEqual([OTHER]);

    const wrong = await findCompanySite({ name: 'TIMONE S.R.L.', vat: VAT }, web(pages, results));
    expect(wrong.match).toBeNull();
    expect(wrong.queries.map((q) => q.query)).toEqual([`"${VAT}"`, `"${VAT}"`, 'TIMONE', `TIMONE partita iva ${VAT}`]);
  });

  it('the quoted number: a result not showing it is never read (engines that ignore quotes)', async () => {
    const f = web({ 'https://timone.it/': html(`Timone P.IVA ${VAT}`) }, { [`"${VAT}"`]: ['https://timone.it/'] });
    f.search = async (query) => (query.startsWith('"')
      ? [{ url: 'https://www.npmjs.com/x', title: 'npm', description: 'packages' }, { url: 'https://timone.it/', title: 'Timone', description: `P. IVA ${VAT}` }]
      : []);
    const r = await findCompanySite({ name: 'TIMONE S.R.L.', vat: VAT, engines: 'bing' }, f);
    expect(r.match?.domain).toBe('timone.it');
    expect(r.candidates.map((c) => c.domain)).not.toContain('npmjs.com');
  });

  it('a site printing another business\'s number too is a match, not exclusive', async () => {
    const f = web({ 'https://studio.it/': html(`Rossi P.IVA ${VAT} - Bianchi P.IVA ${OTHER}`) }, { STUDIO: ['https://studio.it/'] });
    const r = await findCompanySite({ name: 'STUDIO SRL', vat: VAT }, f);
    expect(r.match).toMatchObject({ domain: 'studio.it', exclusive: false });
    const g = web({ 'https://studio.it/': html(`Rossi P.IVA ${VAT} realizzato da Web Srl P.IVA ${OTHER}`) }, { STUDIO: ['https://studio.it/'] });
    expect((await findCompanySite({ name: 'STUDIO SRL', vat: VAT }, g)).match).toMatchObject({ exclusive: true });
  });

  it('every search runs with its own budget of `limit` sites', async () => {
    const junk = ['https://j1.it/', 'https://j2.it/', 'https://j3.it/', 'https://j4.it/'];
    const pages: Record<string, string> = Object.fromEntries(junk.map((u) => [u, html('niente')]));
    pages['https://imi.it/'] = html(`IMI srl P.IVA ${VAT}`);
    const f = web(pages, { [`${tradingName('I.M.I. S.R.L.')} BERGAMO`]: ['https://imi.it/'], [`"${VAT}"`]: junk });
    const r = await findCompanySite({ name: 'I.M.I. S.R.L.', vat: VAT, city: 'BERGAMO', limit: 3 }, f);
    expect(r.match?.domain).toBe('imi.it');
    expect(r.candidates.map((c) => c.domain)).toEqual(['j1.it', 'j2.it', 'j3.it', 'j4.it', 'imi.it']);
  });

  it('reads at most `limit` sites, and returns only the formats asked for', async () => {
    const pages = Object.fromEntries(['a', 'b', 'c'].map((d) => [`https://${d}.it/`, html(`P.IVA ${OTHER} ${d}@${d}.it`)]));
    const r = await findCompanySite({ name: 'X SRL', vat: VAT, limit: 2, formats: ['emails'] }, web(pages, { X: ['https://a.it/', 'https://b.it/', 'https://c.it/'] }));
    expect(r.candidates.map((c) => c.domain)).toEqual(['a.it', 'b.it']);
    expect(r.candidates[0]).toHaveProperty('emails', ['a@a.it']);
    expect(r.candidates[0]).not.toHaveProperty('vatNumbers');
  });
});

describe('the tools', () => {
  afterEach(() => vi.unstubAllGlobals());

  const staticPage = (url: string, body: string) => ({ json: { status: 200, url, html: html(body), size: 1000, challenged: false, content_type: 'text/html' } });

  it('web_company_site answers JSON through SearXNG and the static fetcher', async () => {
    fakeSidecars({
      searxng: () => ({ json: { results: [{ url: 'https://www.timone.it/', title: 'Timone', content: '' }] } }),
      scrapling: (p, b) => (p === '/static' ? staticPage(b.url, `Timone P.IVA ${VAT}`) : { status: 404, json: {} }),
    });
    const r = await functionMap.web_company_site({ name: 'TIMONE S.R.L.', vat: VAT, engines: 'bing' });
    expect(r.isError).toBe(false);
    expect((r.data as any).match).toMatchObject({ domain: 'timone.it', vatNumber: { value: `IT${VAT}` } });
  });

  it('web_search with formats fetches each result (Firecrawl /search scrapeOptions)', async () => {
    fakeSidecars({
      searxng: () => ({ json: { results: [{ url: 'https://a.it/', title: 'A', content: 'a' }, { url: 'https://b.it/', title: 'B', content: 'b' }] } }),
      scrapling: (p, b) => (p === '/static' ? staticPage(b.url, `P.IVA ${b.url.includes('a.it') ? VAT : OTHER}`) : { status: 404, json: {} }),
    });
    const r = await functionMap.web_search({ query: 'x', formats: ['vatNumbers'] });
    expect(r.isError).toBe(false);
    expect((r.data as any[]).map((x) => [x.url, x.title, x.success, x.vatNumbers.map((v: any) => v.number)])).toEqual([
      ['https://a.it/', 'A', true, [VAT]],
      ['https://b.it/', 'B', true, [OTHER]],
    ]);
  });
});

describe('yahoo-it', () => {
  afterEach(() => vi.unstubAllGlobals());
  const serp = `<html><head><title>X - Yahoo Search Results</title></head><body><div class="algo"><div class="compTitle"><a href="https://www.timone.it/"><h3>Timone</h3></a></div><div class="compText">agenzia</div></div></body></html>`;

  const page = (html: string) => ({ results: [{ action: 'goto', ok: true, value: { status: 200 } }, { action: 'eval', ok: true, value: html }] });
  /** Search once with SEARCH_EXITS=flat,default; `flat` answers what `session` says. */
  async function search(seen: string[], session: () => Record<string, unknown>) {
    vi.stubEnv('SEARCH_EXITS', 'flat, default');
    fakeSidecars({
      camoufox: (p, b) => { seen.push(`camoufox ${b.proxy}`); return { json: { session: b.session, url: null, results: [], ...session() } }; },
      scrapling: (p, b) => { seen.push(`scrapling ${b.mode}`); return { json: { status: 200, url: b.url, html: serp } }; },
    });
    const { searchSearXNG } = await import('../src/searxng.js');
    expect((await searchSearXNG('x', { engines: 'yahoo-it' })).map((r) => r.url)).toEqual(['https://www.timone.it/']);
  }
  afterEach(() => { vi.unstubAllEnvs(); vi.useRealTimers(); });

  it('uses the first exit named in SEARCH_EXITS, in a Camoufox session', async () => {
    const seen: string[] = [];
    await search(seen, () => page(serp));
    expect(seen).toEqual(['camoufox flat']);
  });

  it('takes the next exit when the page is not a results page', async () => {
    const seen: string[] = [];
    await search(seen, () => page('<html><title>Consent</title></html>'));
    expect(seen).toEqual(['camoufox flat', 'scrapling stealth']);
  });

  it('skips an unavailable exit until its time is up, then returns to it', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const seen: string[] = [];
    const down = () => ({ error: 'exit_unavailable: the proxy answered 503', retry_after_s: 540 });
    await search(seen, down);
    await search(seen, down);
    expect(seen).toEqual(['camoufox flat', 'scrapling stealth', 'scrapling stealth']);
    vi.setSystemTime(Date.now() + 541_000);
    await search(seen, () => page(serp));
    expect(seen.at(-1)).toBe('camoufox flat');
  });

  it('without SEARCH_EXITS it is the default exit alone', async () => {
    const { searchExits } = await import('../src/yahoo.js');
    vi.stubEnv('SEARCH_EXITS', '');
    expect(searchExits()).toEqual(['default']);
  });
});
