// web_company_site: a company's name (and its VAT number, and town) → its own website,
// proved by the VAT number the site prints. One call does what a person would: search the
// name, open the first results, look for the VAT number in each site's footer and contact
// pages, and keep the site that prints it.
//
// Firecrawl has the parts (/search with scrapeOptions, /scrape formats) but no answer to
// "which site is this company's": here the answer is DETERMINISTIC. EU law makes a business
// print its VAT number on its site (e-commerce directive art. 5), and the number carries its
// own checksum, so a site printing the number asked for is that company's. A name that
// resembles proves nothing, so with no `vat` there is no `match`: the sites read come back
// for the caller to judge.
//
// Measured 2026-12-23 on Italian estate agencies whose site was known: Yahoo with the trading
// name and the town put the site first for 6 of 12; the quoted VAT number on SearXNG's
// engines found some of the rest. 2026-12-24, on 243 professionals' practices: Yahoo refuses the
// flat-fee exits after some 100 searches, for hours and at any pace, while the quoted number was
// answered 235 times out of 235 and found two sites in three of all found. So the number is
// searched first, and the name only when no site printing it came back. (Since the same day a
// Yahoo search leaves from a new address each time, see yahoo.ts: a batch can use both.)
//
// The search and the page fetcher are injected (functions.ts wires the real ones), so this
// file is pure logic to test.

import { getDomain, getHostname } from 'tldts';
import { extractFormats, type Format, type VatNumber } from './extract.js';
import { errMsg } from './log.js';
import { isDeadSite } from './static.js';
import type { SearchResult } from './types.js';

export const COMPANY_FORMATS = ['links', 'emails', 'phoneNumbers', 'vatNumbers'] as const;
export type CompanyFormat = (typeof COMPANY_FORMATS)[number];
export const DEFAULT_COMPANY_FORMATS: CompanyFormat[] = ['emails', 'phoneNumbers', 'vatNumbers'];
export const COMPANY_DEADLINE_MS = 90_000;
/** Pages read on one site beyond its homepage. */
const MAX_EXTRA_PAGES = 3;
/** A site printing more distinct VAT numbers than this lists businesses: a directory or a network. */
export const MAX_SITE_VATS = 3;
const READ_CONCURRENCY = 3;

export const COMPANY_SEARCHES = ['vat', 'name'] as const;
export type CompanySearch = (typeof COMPANY_SEARCHES)[number];

export type CompanyParams = {
  name: string;
  vat?: string;
  city?: string;
  country?: string;
  /** Sites read at most per search (default 3). */
  limit?: number;
  engines?: string;
  /** Which searches to run (default both): `vat` alone never touches Yahoo. */
  by?: CompanySearch[];
  formats?: CompanyFormat[];
};

export type CompanyFetchers = {
  search: (query: string, engines: string | undefined) => Promise<SearchResult[]>;
  /** A page's HTML; throws when it cannot be fetched (a dead host's message says so). */
  page: (url: string, deadlineAt: number) => Promise<{ status: number; url: string; html: string }>;
  /** A site's contact/legal pages from its sitemaps, most relevant first. */
  sitemapPages: (domain: string, deadlineAt: number) => Promise<string[]>;
};

export type SiteVat = VatNumber & { url: string };
export type SiteRead = {
  domain: string;
  url: string;
  title: string;
  rank: number;
  query: string;
  status: 'read' | 'unreachable' | 'error';
  matches: boolean;
  pages: string[];
  vatNumbers: SiteVat[];
  emails: string[];
  phoneNumbers: string[];
  links?: string[];
  error?: string;
};
export type QueryOutcome = { query: string; engines: string; results: number; error?: string };
export type CompanyResult = {
  match: null | {
    domain: string;
    url: string;
    rank: number;
    query: string;
    vatNumber: { value: string; context: string };
    /** False when the site also prints another valid VAT number, not a maker's: a site two
     *  businesses share (partners, a group), where the number asked for is one of them. */
    exclusive: boolean;
    emails: string[];
    phoneNumbers: string[];
    pages: string[];
  };
  candidates: Partial<SiteRead>[];
  queries: QueryOutcome[];
  took_ms: number;
};

// ── The query ────────────────────────────────────────────────────────

/** Legal forms and liquidation, with and without dots; never part of what a business trades as. */
const LEGAL = [
  /\bsociet[aà]'?\s+(?:a\s+responsabilit[aà]'?\s+limitata(?:\s+semplificata|\s+a\s+capitale\s+ridotto)?|in\s+accomandita\s+(?:semplice|per\s+azioni)|in\s+nome\s+collettivo|per\s+azioni|semplice|cooperativa(?:\s+a\s+r\.?\s*l\.?)?)/gi,
  /\b(?:s\.?\s?r\.?\s?l\.?\s?s\.?|s\.?\s?r\.?\s?l\.?(?:\s+semplificata)?|s\.?\s?a\.?\s?s\.?|s\.?\s?n\.?\s?c\.?|s\.?\s?p\.?\s?a\.?|s\.?\s?a\.?\s?p\.?\s?a\.?|s\.?\s?s\.?|soc\.?\s+coop\.?|scarl|unipersonale|gmbh|ltd|in\s+liquidazione)(?=\s|$|[,.;)-])/gi,
  /\s(?:&|e)\s*c(?:o)?\.?(?=\s|$)/gi,
]

/** Italian words that say a name is a regulated professional's or their practice's. */
const PRACTICE = /\b(studio\s+(?:legale|notarile|tecnico|associato|commerciale|tributario|professionale|di\s+(?:architettura|ingegneria|progettazione|consulenza))|avv(?:\.|ocat[oaie]|ocatessa)|nota(?:io|ia|i)|geom(?:\.|etr[aei])|arch(?:\.|itett[oaie])|ing(?:\.|egner[ei])|commercialist[aie])(?=\s|$|[,.;)-])/i;

/** The name a business trades under: "AGENZIA IL TIMONE S.N.C. DI MAURO CORDANO & C." → "AGENZIA IL TIMONE". */
export function tradingName(name: string): string {
  let s = ` ${name.replace(/[’`]/g, "'")} `;
  for (const re of LEGAL) s = s.replace(re, ' ');
  // "<trading name> DI <owner>": the owner is a person, not what the site is called. A
  // professional's practice IS called after the person: "STUDIO LEGALE DI MARIO ROSSI",
  // "STUDIO DI ARCHITETTURA ROSSI", "geometra Mario Di Stefano" keep every word.
  const di = PRACTICE.test(s) ? -1 : s.search(/\S\s+di\s+\S/i);
  if (di >= 0) s = s.slice(0, di + 1);
  return s.replace(/\s+/g, ' ').replace(/^[\s,.;:-]+|[\s,.;:&-]+$/g, '').trim() || name.trim();
}

/** "IT01234567897", "01234567897" → the bare number, or undefined when it is not one. */
export function bareVat(vat: string | undefined, country = 'IT'): string | undefined {
  if (!vat) return undefined;
  const v = vat.toUpperCase().replace(/[\s.-]/g, '');
  const bare = v.startsWith(country.toUpperCase()) ? v.slice(country.length) : v;
  return /^[0-9A-Z]{6,14}$/.test(bare) ? bare : undefined;
}

/** The searches to run, in order, stopping at the first site that prints the number. */
export function companyQueries(p: CompanyParams): { query: string; engines: string | undefined; vatQuery?: string }[] {
  const trading = tradingName(p.name);
  const vat = bareVat(p.vat, p.country);
  const own = (fallback: string | undefined) => p.engines ?? fallback;
  const by = p.by ?? COMPANY_SEARCHES;
  const qs: { query: string; engines: string | undefined; vatQuery?: string }[] = [];
  if (vat && by.includes('vat')) {
    // Measured 2026-12-24 on 35 numbers: Yahoo showed 23 of them, SearXNG's engines 18.
    const number = { query: `"${vat}"`, vatQuery: vat };
    qs.push({ ...number, engines: own('yahoo-it') });
    if (!p.engines) qs.push({ ...number, engines: undefined });
  }
  if (by.includes('name')) {
    qs.push({ query: [trading, p.city].filter(Boolean).join(' '), engines: own('yahoo-it') });
    if (vat) qs.push({ query: `${trading} partita iva ${vat}`, engines: own('yahoo-it') });
  }
  return qs;
}

// ── Candidates ───────────────────────────────────────────────────────

/** Sites that list businesses rather than being one's own: social networks, portals,
 *  company directories, franchise networks, encyclopaedias. Registrable domains. */
export const SHARED_SITES = new Set([
  'facebook.com', 'instagram.com', 'linkedin.com', 'twitter.com', 'x.com', 'youtube.com', 'tiktok.com', 'pinterest.com',
  'linktr.ee', 'wa.me', 'whatsapp.com', 'google.com', 'goo.gl', 'g.page', 'wikipedia.org', 'wikidata.org', 'yahoo.com', 'bing.com',
  'tripadvisor.it', 'tripadvisor.com', 'booking.com', 'airbnb.it', 'airbnb.com', 'yelp.it', 'yelp.com', 'trustpilot.com',
  // Italian property portals and franchise networks
  'immobiliare.it', 'idealista.it', 'casa.it', 'subito.it', 'wikicasa.it', 'trovacasa.it', 'immobili.it', 'casadalprivato.it',
  'bakeca.it', 'kijiji.it', 'getrix.it', 'gestionaleimmobiliare.it', 'tecnocasa.it', 'tecnorete.it', 'remax.it', 'gabetti.it',
  'engelvoelkers.com', 'coldwellbanker.it', 'toscano.it', 'frimm.com', 'fondocasa.it', 'solocase.it', 'professionecasa.it',
  'grimaldi.net', 'tempocasa.it', 'fiaip.it', 'fimaa.it',
  // the professions' councils and directories
  'consiglionazionaleforense.it', 'notariato.it', 'commercialisti.it', 'cng.it', 'awn.it', 'prontopro.it', 'instapro.it', 'houzz.it',
  'archiportale.com', 'archilovers.com', 'archello.com', 'divisare.com', 'avvocato360.it',
  'legalrank.it', '36geometri.com', 'geometrian.it', 'notai.it', 'notaioa.it', 'edilnet.it',
  // company directories and registries
  'reteimprese.it', 'firmania.it', 'coobiz.it', 'visurissima.it', 'visura.pro', 'empresite.it', 'cybo.com', 'fourfinance.it',
  'quotalo.it', 'amministrazionicomunali.it', 'camcom.it', 'anruferauskunft.de', 'money.it',
  'ufficiocamerale.it', 'reportaziende.it', 'informazione-aziende.it', 'paginegialle.it', 'paginebianche.it', 'registroaziende.it',
  'registroimprese.it', 'fatturatoitalia.it', 'atoka.io', 'companyreports.it', 'opencorporates.com', 'cerved.com', 'infocamere.it',
  'kompass.com', 'europages.it', 'europages.com', 'aziende.it', 'icribis.com', 'trovaaziende.it', 'cylex-italia.it', 'misterimprese.it',
  'impresaitalia.info', 'ipaidata.it', 'italiaonline.it', 'virgilio.it', 'infobel.com', 'hotfrog.it', 'tuttocitta.it', 'aziende-italia.com',
  'dnb.com', 'zoominfo.com', 'crunchbase.com', 'b2bhint.com', 'emis.com', 'creditsafe.com', 'ufficiocamerale.com', 'visureitalia.com',
  'registrodelleimprese.it', 'telemaco.infocamere.it', 'inipec.gov.it', 'agenziaentrate.gov.it',
]);

/** A result URL → its registrable domain, or null when it is a shared site or not the web. */
export function candidateDomain(url: string): string | null {
  if (!/^https?:\/\//i.test(url)) return null;
  const d = getDomain(url);
  if (!d || SHARED_SITES.has(d)) return null;
  // a regional or country variant of a shared site (it.linkedin.com is caught above; facebook.it is not)
  const label = d.split('.')[0]!;
  if (['facebook', 'instagram', 'linkedin', 'tripadvisor', 'paginegialle', 'paginebianche', 'idealista', 'immobiliare'].includes(label)) return null;
  return d;
}

// ── Reading a site ───────────────────────────────────────────────────

/** The pages most likely to print the VAT number: contact first, then legal notes. */
const PAGE_RULES = [/contatt|contact|dove-?siamo/i, /note-?legali|legal|impressum|termini|condizioni/i, /privacy|cookie/i, /chi-?siamo|about|azienda|agenzia|studio/i];

/** Up to `max` of a site's own links, contact and legal pages first. */
export function contactPages(links: readonly string[], domain: string, max = MAX_EXTRA_PAGES): string[] {
  const own = links.filter((l) => {
    const h = getHostname(l);
    return !!h && (h === domain || h.endsWith(`.${domain}`));
  });
  const picked: string[] = [];
  for (const rule of PAGE_RULES) {
    for (const l of own) {
      let path = l;
      try {
        path = decodeURIComponent(new URL(l).pathname);
      } catch {
        /* keep the raw link */
      }
      if (rule.test(path) && !picked.includes(l)) picked.push(l);
      if (picked.length >= max) return picked;
    }
  }
  return picked;
}

/** The maker's words, printed before the number: the web designer's, not the owner's. */
const MAKER = /(realizzat|powered\s*by|design(?:ed)?\s*by|web\s*design|credits?|sviluppat|creat[oa]\s+da|a\s+cura\s+di|web\s*agency|hosting|\bseo\b|made\s+by|developed|grafica)/i;

export function isMakers(v: VatNumber): boolean {
  const i = v.context.replace(/[ .]/g, '').indexOf(v.number);
  const before = i < 0 ? v.context : v.context.replace(/[ .]/g, '').slice(0, i);
  return MAKER.test(before);
}

/** Mailbox providers: an address there names no business's own domain. */
const MAILBOXES = /^(gmail|googlemail|libero|hotmail|outlook|live|msn|yahoo|ymail|icloud|me|alice|tin|tiscali|virgilio|email|fastwebnet|inwind|iol|aruba|pec|legalmail|postacert|katamail|tim|vodafone|teletu|jumpy|supereva)\./;

/** A number printed beside ANOTHER domain's address belongs to that business: a site hosting
 *  another agency's pages ("P.IVA X info@agenziacontinental.it" on silver.bo.it, measured
 *  2026-12-23), a network's privacy notice. A free mailbox (gmail…) names no one. */
export function namesOtherDomain(v: VatNumber, domain: string): boolean {
  const own = domain.toLowerCase().replace(/^www\./, '');
  const named = [...v.context.toLowerCase().matchAll(/(?:@|www\.|https?:\/\/)([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})/g)].map((m) => m[1]!.replace(/^www\./, ''));
  return named.some((d) => !MAILBOXES.test(d) && d !== own && !d.endsWith(`.${own}`) && !own.endsWith(`.${d}`));
}

/** The printed number this site states as its own, when it is `vat`: not in a maker's credit,
 *  not beside another domain's address, and not on a site listing many businesses. */
export function ownVat(site: Pick<SiteRead, 'vatNumbers' | 'domain'>, vat: string): SiteVat | undefined {
  if (new Set(site.vatNumbers.map((v) => v.value)).size > MAX_SITE_VATS) return undefined;
  return site.vatNumbers.find((v) => v.number === vat && !isMakers(v) && !namesOtherDomain(v, site.domain));
}

type Candidate = { domain: string; url: string; title: string; rank: number; query: string };

export async function readSite(c: Candidate, formats: readonly CompanyFormat[], vat: string | undefined, f: CompanyFetchers, deadlineAt: number): Promise<SiteRead> {
  const site: SiteRead = { ...c, status: 'read', matches: false, pages: [], vatNumbers: [], emails: [], phoneNumbers: [] };
  const want: Format[] = [...new Set<Format>(['links', 'vatNumbers', 'emails', 'phoneNumbers', ...formats])];
  const emails = new Set<string>(), phones = new Set<string>();
  const take = (html: string, url: string) => {
    site.pages.push(url);
    const x = extractFormats(html, url, want);
    for (const v of x.vatNumbers ?? []) if (!site.vatNumbers.some((s) => s.value === v.value)) site.vatNumbers.push({ ...v, url });
    for (const e of x.emails ?? []) emails.add(e);
    for (const p of x.phoneNumbers ?? []) phones.add(p);
    return x.links ?? [];
  };
  let links: string[];
  // the homepage of the host the search found (www. or not), so no redirect is needed
  let homeUrl = `https://${c.domain}/`;
  try {
    homeUrl = `${new URL(c.url).origin}/`;
  } catch {
    /* the bare domain */
  }
  try {
    const home = await f.page(homeUrl, deadlineAt);
    if (home.status >= 400 || !home.html) return { ...site, status: 'unreachable', error: `HTTP ${home.status}` };
    links = take(home.html, home.url || homeUrl);
  } catch (err) {
    const msg = errMsg(err);
    return { ...site, status: isDeadSite(msg) ? 'unreachable' : 'error', error: msg.slice(0, 300) };
  }
  // The homepage did not state the number asked for (or, with none asked, any number):
  // the contact and legal pages are where a business prints it.
  const stated = vat ? site.vatNumbers.some((v) => v.number === vat) : site.vatNumbers.length > 0;
  if (!stated) {
    let next = contactPages(links, c.domain);
    if (!next.length) next = contactPages(await f.sitemapPages(c.domain, deadlineAt).catch(() => []), c.domain);
    for (const url of next) {
      if (Date.now() >= deadlineAt) break;
      try {
        const p = await f.page(url, deadlineAt);
        if (p.status < 400 && p.html) take(p.html, p.url || url);
      } catch {
        /* one page missing is not the site missing */
      }
      if (vat && site.vatNumbers.some((v) => v.number === vat)) break;
    }
  }
  site.emails = [...emails];
  site.phoneNumbers = [...phones];
  if (formats.includes('links')) site.links = links;
  site.matches = !!vat && !!ownVat(site, vat);
  return site;
}

/** A site as returned: only the formats asked for (every one is read, to decide the match). */
function asked(c: SiteRead, formats: readonly CompanyFormat[]): Partial<SiteRead> {
  const { vatNumbers, emails, phoneNumbers, links, ...rest } = c;
  return {
    ...rest,
    ...(formats.includes('vatNumbers') ? { vatNumbers } : {}),
    ...(formats.includes('emails') ? { emails } : {}),
    ...(formats.includes('phoneNumbers') ? { phoneNumbers } : {}),
    ...(formats.includes('links') && links ? { links } : {}),
  };
}

// ── The search ───────────────────────────────────────────────────────

export async function findCompanySite(p: CompanyParams, f: CompanyFetchers, deadlineMs = COMPANY_DEADLINE_MS): Promise<CompanyResult> {
  const t0 = Date.now();
  const deadlineAt = t0 + deadlineMs;
  const limit = p.limit ?? 3;
  const formats = p.formats ?? DEFAULT_COMPANY_FORMATS;
  const vat = bareVat(p.vat, p.country);
  const queries: QueryOutcome[] = [];
  const candidates: SiteRead[] = [];
  const seen = new Set<string>();
  let match: SiteRead | undefined;

  for (const q of companyQueries(p)) {
    if (match || Date.now() >= deadlineAt) break;
    let results: SearchResult[];
    try {
      results = await f.search(q.query, q.engines);
      queries.push({ query: q.query, engines: q.engines ?? 'default', results: results.length });
    } catch (err) {
      queries.push({ query: q.query, engines: q.engines ?? 'default', results: 0, error: errMsg(err).slice(0, 300) });
      continue;
    }
    const fresh: Candidate[] = [];
    results.forEach((r, i) => {
      const domain = candidateDomain(r.url);
      if (!domain || seen.has(domain) || fresh.length >= limit) return;
      // the number searched for: engines that ignore the quotes answer anything, so a result
      // counts only when it shows the number
      if (q.vatQuery && !`${r.url} ${r.title} ${r.description}`.replace(/[\s.]/g, '').includes(q.vatQuery)) return;
      seen.add(domain);
      fresh.push({ domain, url: r.url, title: r.title, rank: i + 1, query: q.query });
    });
    // a few sites at a time; the best-ranked one printing the number wins
    for (let i = 0; i < fresh.length && !match && Date.now() < deadlineAt; i += READ_CONCURRENCY) {
      const batch = await Promise.all(fresh.slice(i, i + READ_CONCURRENCY).map((c) => readSite(c, formats, vat, f, deadlineAt)));
      candidates.push(...batch);
      match = batch.find((s) => s.matches);
    }
  }

  const own = match && vat ? ownVat(match, vat)! : undefined;
  return {
    match: match && own
      ? { domain: match.domain, url: own.url, rank: match.rank, query: match.query, vatNumber: { value: own.value, context: own.context },
          exclusive: !match.vatNumbers.some((v) => v.number !== vat && !isMakers(v)),
          emails: match.emails, phoneNumbers: match.phoneNumbers, pages: match.pages }
      : null,
    candidates: candidates.map((c) => asked(c, formats)),
    queries,
    took_ms: Date.now() - t0,
  };
}
