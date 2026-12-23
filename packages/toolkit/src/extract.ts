// What can be read off a page without guessing: the `formats` web_fetch and
// web_crawl accept beside markdown, named after Firecrawl's /scrape formats
// (`links`, `emails`, `phoneNumbers`), plus `vatNumbers`, which Firecrawl does
// not have.
//
// Deterministic on purpose, with no LLM: Firecrawl's LLM `/extract` was retired
// in December 2026, and a VAT number carries its own checksum, so a pattern is
// exact where a model can invent a digit. The rules are maintained libraries, not
// ours: phone numbers are Google's libphonenumber (libphonenumber-js, full
// metadata), VAT checksums are python-stdnum's (the `stdnum` port, every EU
// country). What is ours is only finding the candidates in a page's text. EU law (e-commerce directive art. 5)
// makes a business print its VAT number on its site, which is why `vatNumbers`
// answers "who runs this site" reliably.
//
// Pure, synchronous, no network: input is the HTML the fetcher returned.

import domino from '@mixmark-io/domino';
import { findPhoneNumbersInText, isSupportedCountry, parsePhoneNumberFromString, type CountryCode } from 'libphonenumber-js/max';
import { euVat, validateVat } from 'stdnum';

export const FORMATS = ['markdown', 'links', 'emails', 'phoneNumbers', 'vatNumbers'] as const;
export type Format = (typeof FORMATS)[number];

export type VatNumber = {
  /** Country prefix + number, as the VIES register writes it: "IT01234567897". */
  value: string;
  country: string;
  number: string;
  /** The printed text around it (±40 chars), so a caller can tell the owner's from a web designer's. */
  context: string;
};

export type Extracted = {
  links?: string[];
  emails?: string[];
  phoneNumbers?: string[];
  vatNumbers?: VatNumber[];
};

const NOISE = 'script, style, noscript, template';
const SCHEME_RE = /^https?:/i;

/** Every requested non-markdown format, from one parse of the page. */
export function extractFormats(html: string, url: string, formats: readonly Format[]): Extracted {
  const want = new Set(formats);
  const out: Extracted = {};
  if (!html || !['links', 'emails', 'phoneNumbers', 'vatNumbers'].some((f) => want.has(f as Format))) return out;
  const doc = domino.createDocument(html, true);
  for (const el of Array.from(doc.querySelectorAll(NOISE))) el.remove();
  const baseHref = doc.querySelector('base[href]')?.getAttribute('href');
  const base = baseHref ? safeUrl(baseHref, url) ?? url : url;
  const hrefs = Array.from(doc.querySelectorAll('a[href]')).map((a) => a.getAttribute('href') ?? '');
  const text = textOf(doc.documentElement);
  if (want.has('links')) out.links = pageLinks(hrefs, base);
  if (want.has('emails')) out.emails = emailsIn(doc, hrefs, text, textOf(doc.documentElement, true));
  const vat = want.has('vatNumbers') || want.has('phoneNumbers') ? vatNumbersIn(text) : [];
  if (want.has('phoneNumbers')) out.phoneNumbers = phoneNumbersIn(hrefs, text, pageCountry(doc, url, vat), vat.map((v) => v.number));
  if (want.has('vatNumbers')) out.vatNumbers = vat;
  return out;
}

// Elements that break a line: text on either side of one is never one word or one number.
const BLOCK = new Set(
  ('address article aside blockquote br dd div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 ' +
    'header hr li main nav ol option p pre section table tbody td tfoot th thead tr ul').split(' '),
);

/**
 * The page's text. A block element (or <br>) is a newline, so adjacent cells never
 * glue into one number; inline elements join, so "i<b>nfo</b>@x.it" stays one address
 * (`spaced`: every element separates, the other reading emailsIn needs).
 */
export function textOf(node: Node, spaced = false): string {
  const parts: string[] = [];
  const walk = (n: Node) => {
    if (n.nodeType === 3) {
      // Whitespace inside a text node, line breaks included, is one space in HTML.
      parts.push((n as Text).data.replace(/[\s\u00a0\u2007\u202f]+/g, ' '));
      return;
    }
    const el = n.nodeType === 1 ? (n as Element).tagName.toLowerCase() : '';
    const sep = BLOCK.has(el) ? '\n' : spaced && el ? ' ' : '';
    parts.push(sep);
    for (const c of Array.from(n.childNodes)) walk(c);
    parts.push(sep);
  };
  walk(node);
  // A block boundary stays a newline, which no digit group, address or number pattern crosses.
  return parts.join('').replace(/[\u200b-\u200d\ufeff\u2060]/g, '').replace(/ *\n[\n ]*/g, '\n').replace(/ {2,}/g, ' ').trim();
}

function safeUrl(href: string, base: string): string | null {
  try {
    return new URL(href, base).href;
  } catch {
    return null;
  }
}

// ── links ────────────────────────────────────────────────────────────

/** Absolute http(s) links, fragment dropped, in page order, once each. */
export function pageLinks(hrefs: string[], base: string): string[] {
  const seen = new Set<string>();
  for (const h of hrefs) {
    const abs = safeUrl(h.trim(), base);
    if (!abs || !SCHEME_RE.test(abs)) continue;
    const u = new URL(abs);
    u.hash = '';
    seen.add(u.href);
  }
  return [...seen];
}

// ── emails ───────────────────────────────────────────────────────────

const EMAIL_RE = /[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,24}/g;
// "logo@2x.png" is a retina asset, not an address.
const ASSET_TLD = /\.(png|jpe?g|gif|webp|svg|avif|css|js|ico|bmp|tiff?)$/i;

/** Cloudflare's email obfuscation: the first byte is the XOR key of the rest. */
export function decodeCfEmail(hex: string): string | null {
  if (!/^[0-9a-f]+$/i.test(hex) || hex.length < 4 || hex.length % 2) return null;
  const key = parseInt(hex.slice(0, 2), 16);
  let s = '';
  for (let i = 2; i < hex.length; i += 2) s += String.fromCharCode(parseInt(hex.slice(i, i + 2), 16) ^ key);
  return s;
}

function cleanEmail(raw: string): string | null {
  const m = raw.trim().toLowerCase().match(new RegExp(`^${EMAIL_RE.source}$`));
  return m && !ASSET_TLD.test(m[0]) ? m[0] : null;
}

/**
 * mailto: links, Cloudflare-protected addresses, and addresses printed in the text.
 * The text is read twice: inline elements joined (`text`: "i<b>nfo</b>@x.it" is one
 * address) and every element spaced (`spaced`: "<span>info@x.it</span><span>Tel</span>"
 * does not become "info@x.ittel"). Of two readings of one address, the one that is
 * not a truncation or a gluing of the other wins.
 */
export function emailsIn(doc: Document, hrefs: string[], text: string, spaced = text): string[] {
  const found: string[] = [];
  for (const h of hrefs) {
    if (/^mailto:/i.test(h)) {
      let addr = h.slice(7).split('?')[0]!;
      try {
        addr = decodeURIComponent(addr);
      } catch {
        /* keep as printed */
      }
      for (const a of addr.split(/[,;]/)) found.push(a);
    }
    const cf = /\/cdn-cgi\/l\/email-protection#([0-9a-f]+)/i.exec(h);
    if (cf) found.push(decodeCfEmail(cf[1]!) ?? '');
  }
  for (const el of Array.from(doc.querySelectorAll('[data-cfemail]'))) {
    found.push(decodeCfEmail(el.getAttribute('data-cfemail') ?? '') ?? '');
  }
  const clean = (xs: string[]) => [...new Set(xs.map(cleanEmail).filter((e): e is string => !!e))];
  const joined = clean([...text.matchAll(EMAIL_RE)].map((m) => m[0]));
  const split = clean([...spaced.matchAll(EMAIL_RE)].map((m) => m[0]));
  // A styled first letter ("<b>i</b>nfo@") is the one legitimate front join: one or
  // two letters. Anything longer glued in front is a neighbour ("1550020info@",
  // "emailinfo@"), and anything glued after the TLD is too ("info@x.ittel").
  const frontJoin = (j: string, s: string) => j !== s && j.endsWith(s) && /^[a-z]{1,2}$/.test(j.slice(0, -s.length));
  const glued = (j: string, s: string) => j !== s && (j.startsWith(s) || (j.endsWith(s) && !frontJoin(j, s)));
  const linked = clean(found);
  const fromText = [
    ...joined.filter((j) => !split.some((s) => glued(j, s))),
    ...split.filter((s) => !joined.some((j) => frontJoin(j, s))),
  ].filter((t) => !linked.some((l) => l !== t && t.includes(l)));
  return clean([...linked, ...fromText]);
}

// ── phone numbers ────────────────────────────────────────────────────

const LANG_COUNTRY: Record<string, CountryCode> = { it: 'IT', de: 'DE', fr: 'FR', es: 'ES', nl: 'NL', pt: 'PT', pl: 'PL', el: 'GR', da: 'DK', sv: 'SE', fi: 'FI', cs: 'CZ', sk: 'SK', sl: 'SI', hr: 'HR', ro: 'RO', hu: 'HU', bg: 'BG' };

/**
 * Where a number printed without +CC is from: <html lang="it-IT">'s region, else
 * its language, else the host's country TLD, else the country of the page's own VAT
 * number. None of them: only international numbers are read.
 */
export function pageCountry(doc: Document, url: string, vat: VatNumber[]): CountryCode | undefined {
  const lang = (doc.documentElement?.getAttribute('lang') ?? '').toLowerCase();
  const region = /^[a-z]{2}[-_]([a-z]{2})$/.exec(lang)?.[1]?.toUpperCase();
  const tld = (() => {
    try {
      return new URL(url).hostname.split('.').pop()!.toUpperCase();
    } catch {
      return '';
    }
  })();
  const fromVat = vat[0]?.country === 'EL' ? 'GR' : vat[0]?.country;
  for (const c of [region, LANG_COUNTRY[lang.slice(0, 2)], tld === 'UK' ? 'GB' : tld, fromVat]) {
    if (c && isSupportedCountry(c)) return c as CountryCode;
  }
  return undefined;
}

/**
 * tel: links and the numbers printed in the text, as E.164 ("+39035461515").
 * libphonenumber finds them and keeps only numbers valid for their country's
 * plan ("00652940164" is not a phone, whatever its "00" suggests). A plan cannot
 * refuse everything: an Italian P.IVA starting 0 is a valid-looking landline
 * ("07130860484" = 071 Ancona), so a number the page prints as its VAT number
 * (`notThese`) is never a phone.
 */
export function phoneNumbersIn(hrefs: string[], text: string, country?: CountryCode, notThese: string[] = []): string[] {
  const vatDigits = new Set(notThese.map((n) => n.replace(/\D/g, '')).filter((n) => n.length >= 8));
  const out: string[] = [];
  for (const h of hrefs) {
    if (!/^(?:tel|callto):/i.test(h)) continue;
    let v = h.replace(/^(?:tel|callto):/i, '');
    try {
      v = decodeURIComponent(v);
    } catch {
      /* keep */
    }
    const p = parsePhoneNumberFromString(v.replace(/^00/, '+'), country);
    if (p?.isValid()) out.push(p.number);
  }
  for (const line of text.split('\n')) {
    for (const m of findPhoneNumbersInText(line, country)) {
      const printed = line.slice(m.startsAt, m.endsAt).replace(/\D/g, '');
      if (m.number.isValid() && ![...vatDigits].some((v) => printed.endsWith(v))) out.push(m.number.number);
    }
  }
  return [...new Set(out)];
}

// ── VAT numbers ──────────────────────────────────────────────────────

// Every EU VAT prefix stdnum checks; Greece prints EL.
const PREFIXES = [...Object.keys(euVat).filter((c) => c !== 'GR'), 'EL'];
const PREFIXED = new RegExp(`\\b(${PREFIXES.join('|')})[ ]?([0-9A-Z](?:[ .-]?[0-9A-Z]){7,13})(?![0-9A-Za-z])`, 'g');

/** python-stdnum's check for one country's VAT number (prefix excluded). */
export function validVat(country: string, number: string): boolean {
  const c = country === 'EL' ? 'GR' : country;
  return validateVat(c, number).isValid === true;
}

// The label may be followed by other words before the number ("P.IVA - C.F e n° iscr.
// Reg. Imprese di Ferrara 01684230384"); the checksum, not the gap, keeps it honest.
const IT_LABEL =
  /(?<![a-z])(?:p\.?\s?\.?\s?iva|partita\s+i\.?v\.?a|p\.\s?i\.?|pi|vat(?:\s+(?:no|number|id|code|reg(?:istration)?))?|c\.\s?f|cf|cod(?:ice)?\.?\s+fisc(?:ale)?)(?![a-z])[^0-9]{0,60}?(\d(?:[ .]?\d){10})(?!\d)/gi;

function around(text: string, at: number, len: number): string {
  return text.slice(Math.max(0, at - 40), at + len + 40).replace(/\s+/g, ' ').trim();
}

/**
 * Checksum-valid VAT numbers printed on the page: any EU country's with its
 * prefix ("DE136695976", "ATU13585627", "EL094259216"), and a bare 11-digit
 * number after an Italian label, which Italian sites print without the prefix.
 */
export function vatNumbersIn(text: string): VatNumber[] {
  const out = new Map<string, VatNumber>();
  const add = (country: string, number: string, at: number, len: number) => {
    const value = `${country}${number}`;
    if (!out.has(value)) out.set(value, { value, country, number, context: around(text, at, len) });
  };
  for (const m of text.matchAll(PREFIXED)) {
    const country = m[1]!;
    const body = m[2]!.replace(/[ .-]/g, '');
    // The pattern may run into the next token; the longest prefix that checks out is the number.
    for (let n = body.length; n >= 8; n--) {
      if (validVat(country, body.slice(0, n))) {
        add(country, body.slice(0, n), m.index!, m[0].length);
        break;
      }
    }
  }
  for (const m of text.matchAll(IT_LABEL)) {
    const number = m[1]!.replace(/[ .]/g, '');
    if (validVat('IT', number)) add('IT', number, m.index!, m[0].length);
  }
  return [...out.values()];
}
