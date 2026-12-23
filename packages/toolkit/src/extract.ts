// What can be read off a page without guessing: the `formats` web_fetch and
// web_crawl accept beside markdown, named after Firecrawl's /scrape formats
// (`links`, `emails`, `phoneNumbers`), plus `vatNumbers`, which Firecrawl does
// not have.
//
// Deterministic on purpose, with no LLM: Firecrawl's LLM `/extract` was retired
// in December 2026, and a VAT number carries its own checksum, so a pattern is
// exact where a model can invent a digit. EU law (e-commerce directive art. 5)
// makes a business print its VAT number on its site, which is why `vatNumbers`
// answers "who runs this site" reliably.
//
// Pure, synchronous, no network: input is the HTML the fetcher returned.

import domino from '@mixmark-io/domino';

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
  if (want.has('phoneNumbers')) out.phoneNumbers = phoneNumbersIn(hrefs, text);
  if (want.has('vatNumbers')) out.vatNumbers = vatNumbersIn(text);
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

// A bare run of digits is as likely a VAT number, a postcode or a price, so a
// printed number counts only when it is international (+CC) or labelled.
const PHONE_LABEL =
  /\b(?:tel(?:efono|ephone)?|phone|ph|cell(?:ulare)?|mobile?|cel|whatsapp|fax|t|m)\b\.?[ ]*[:.]?\s*((?:\+|00)?\d[\d ./()-]{5,20}\d)/gi;
const PHONE_INTL = /(?<![\w+])((?:\+|00)[1-9]\d{0,2}[ ./-]?(?:\(?\d{1,5}\)?[ ./-]?){1,5}\d{2,})/g;

/** Digits only, a leading + kept ("00" read as "+"); 6–15 digits as E.164 allows. */
export function normalizePhone(raw: string): string | null {
  const t = raw.trim();
  const plus = /^(?:\+|00)/.test(t);
  let digits = t.replace(/\D/g, '');
  if (t.startsWith('00')) digits = digits.slice(2);
  if (digits.length < 6 || digits.length > 15) return null;
  return plus ? `+${digits}` : digits;
}

/** tel: links, international numbers, and labelled numbers in the text. */
export function phoneNumbersIn(hrefs: string[], text: string): string[] {
  const found: string[] = [];
  for (const h of hrefs) {
    if (/^(?:tel|callto):/i.test(h)) {
      let v = h.replace(/^(?:tel|callto):/i, '');
      try {
        v = decodeURIComponent(v);
      } catch {
        /* keep */
      }
      found.push(v);
    }
  }
  for (const m of text.matchAll(PHONE_LABEL)) found.push(m[1]!);
  for (const m of text.matchAll(PHONE_INTL)) found.push(m[1]!);
  return [...new Set(found.map(normalizePhone).filter((p): p is string => !!p))];
}

// ── VAT numbers ──────────────────────────────────────────────────────

type Rule = { country: string; re: RegExp; valid: (n: string) => boolean };
const d = (s: string) => s.split('').map(Number);

/** IT: partita IVA, 11 digits, Luhn-like check digit. */
export function validIT(n: string): boolean {
  if (!/^\d{11}$/.test(n) || /^0{7}/.test(n)) return false;
  let t = 0;
  d(n).slice(0, 10).forEach((x, i) => {
    t += i % 2 ? (x * 2 > 9 ? x * 2 - 9 : x * 2) : x;
  });
  return (10 - (t % 10)) % 10 === Number(n[10]);
}
/** DE: USt-IdNr, 9 digits, ISO 7064 MOD 11,10. */
export function validDE(n: string): boolean {
  if (!/^[1-9]\d{8}$/.test(n)) return false;
  let p = 10;
  for (const x of d(n).slice(0, 8)) {
    let s = (x + p) % 10;
    if (s === 0) s = 10;
    p = (2 * s) % 11;
  }
  return (11 - p) % 10 === Number(n[8]);
}
/** FR: 2-char key + SIREN; a numeric key is (12 + 3·(SIREN mod 97)) mod 97. */
export function validFR(n: string): boolean {
  const m = /^([0-9A-HJ-NP-Z]{2})(\d{9})$/.exec(n);
  if (!m) return false;
  if (!/^\d\d$/.test(m[1]!)) return true; // alphanumeric keys have no public check
  return Number(m[1]) === (12 + 3 * (Number(m[2]) % 97)) % 97;
}
/** BE: 10 digits starting 0 or 1, the last two = 97 − (first eight mod 97). */
export function validBE(n: string): boolean {
  if (!/^[01]\d{9}$/.test(n)) return false;
  return 97 - (Number(n.slice(0, 8)) % 97) === Number(n.slice(8));
}
/** NL: 9 digits + B + 2; the old mod-11 check or the sole-trader mod-97 one. */
export function validNL(n: string): boolean {
  const m = /^(\d{9})B(\d{2})$/.exec(n);
  if (!m) return false;
  const x = d(m[1]!);
  const s = x.slice(0, 8).reduce((a, v, i) => a + v * (9 - i), 0) - x[8]!;
  if (s % 11 === 0) return true;
  const num = `NL${n}`.replace(/[A-Z]/g, (c) => String(c.charCodeAt(0) - 55));
  let r = 0;
  for (const c of num) r = (r * 10 + Number(c)) % 97;
  return r === 1;
}
/** AT: U + 8 digits. */
export function validAT(n: string): boolean {
  const m = /^U(\d{8})$/.exec(n);
  if (!m) return false;
  const x = d(m[1]!);
  let s = 0;
  for (let i = 0; i < 7; i++) {
    const v = i % 2 ? x[i]! * 2 : x[i]!;
    s += i % 2 ? Math.floor(v / 10) + (v % 10) : v;
  }
  return (10 - ((s + 4) % 10)) % 10 === x[7];
}
/** PT: NIF, 9 digits, mod 11. */
export function validPT(n: string): boolean {
  if (!/^\d{9}$/.test(n)) return false;
  const x = d(n);
  const c = 11 - (x.slice(0, 8).reduce((a, v, i) => a + v * (9 - i), 0) % 11);
  return (c >= 10 ? 0 : c) === x[8];
}

// A digit group may be printed with single spaces or dots inside it ("IT 012 345 678 97").
const g = (n: number) => `\\d(?:[ .]?\\d){${n - 1}}`;
const RULES: Rule[] = [
  { country: 'IT', re: new RegExp(`\\bIT[ ]?(${g(11)})(?!\\d)`, 'g'), valid: validIT },
  { country: 'DE', re: new RegExp(`\\bDE[ ]?(${g(9)})(?!\\d)`, 'g'), valid: validDE },
  { country: 'FR', re: new RegExp(`\\bFR[ ]?([0-9A-HJ-NP-Z]{2}[ ]?${g(9)})(?!\\d)`, 'g'), valid: validFR },
  { country: 'BE', re: new RegExp(`\\bBE[ ]?(${g(10)})(?!\\d)`, 'g'), valid: validBE },
  { country: 'NL', re: new RegExp(`\\bNL[ ]?(${g(9)}[ ]?B[ ]?\\d\\d)(?!\\d)`, 'g'), valid: validNL },
  { country: 'AT', re: /\bATU[ ]?(\d{8})(?!\d)/g, valid: (n) => validAT(`U${n}`) },
  { country: 'PT', re: new RegExp(`\\bPT[ ]?(${g(9)})(?!\\d)`, 'g'), valid: validPT },
];
// An unprefixed number counts only after a label, and only as Italian: Italian
// sites print the partita IVA bare ("P.IVA 01234567897"); elsewhere the prefix
// is the norm. "C.F." is there because a company's codice fiscale IS its P.IVA.
// The label may be followed by other words before the number ("P.IVA - C.F e n° iscr.
// Reg. Imprese di Ferrara 01684230384"); the checksum, not the gap, keeps it honest.
const IT_LABEL =
  /(?<![a-z])(?:p\.?\s?\.?\s?iva|partita\s+i\.?v\.?a|p\.\s?i\.?|pi|vat(?:\s+(?:no|number|id|code|reg(?:istration)?))?|c\.\s?f|cf|cod(?:ice)?\.?\s+fisc(?:ale)?)(?![a-z])[^0-9]{0,60}?(\d(?:[ .]?\d){10})(?!\d)/gi;

function around(text: string, at: number, len: number): string {
  return text.slice(Math.max(0, at - 40), at + len + 40).replace(/\s+/g, ' ').trim();
}

/** Checksum-valid VAT numbers printed on the page, prefixed or after an Italian label. */
export function vatNumbersIn(text: string): VatNumber[] {
  const out = new Map<string, VatNumber>();
  const add = (country: string, raw: string, at: number, len: number, valid: (n: string) => boolean) => {
    const number = raw.replace(/[ .]/g, '');
    if (!valid(number)) return;
    const value = `${country}${country === 'AT' ? `U${number}` : number}`;
    if (!out.has(value)) out.set(value, { value, country, number: country === 'AT' ? `U${number}` : number, context: around(text, at, len) });
  };
  for (const r of RULES) for (const m of text.matchAll(r.re)) add(r.country, m[1]!, m.index!, m[0].length, r.valid);
  for (const m of text.matchAll(IT_LABEL)) add('IT', m[1]!, m.index!, m[0].length, validIT);
  return [...out.values()];
}
