// The deterministic formats. The footers below are what real Italian agency
// sites print (2026-12-23 sample of 292 sites), reduced to the line that matters.
import { describe, expect, it } from 'vitest';
import { decodeCfEmail, extractFormats, phoneNumbersIn, validVat, vatNumbersIn } from '../src/extract.js';

const page = (body: string) => `<html><head><title>t</title></head><body>${body}</body></html>`;
const vats = (body: string) => extractFormats(page(body), 'https://x.it/', ['vatNumbers']).vatNumbers!.map((v) => v.value);

describe('checksums (python-stdnum)', () => {
  it.each([
    ['IT', '07130860484', '07130860485'],
    ['IT', '00743110157', '00000000000'],
    ['DE', '136695976', '136695977'],
    ['FR', '40303265045', '41303265045'],
    ['BE', '0403019261', '0403019262'],
    ['NL', '004495445B01', '004495446B01'],
    ['AT', 'U13585627', 'U13585628'],
    ['PT', '501964843', '501964844'],
    ['ES', 'B12345674', 'B12345675'],
    ['PL', '5260250274', '5260250275'],
    ['EL', '094259216', '094259217'],
  ])('%s accepts %s and refuses %s', (country, good, bad) => {
    expect(validVat(country, good)).toBe(true);
    expect(validVat(country, bad)).toBe(false);
  });
});

describe('vatNumbers', () => {
  it.each([
    ['P.IVA 07130860484', 'P.IVA'],
    ['P. IVA: 07130860484', 'spaced label'],
    ['Partita IVA n. 07130860484', 'partita iva n.'],
    ['P.I. 07130860484 Copyright', 'P.I. (a label ending in a dot)'],
    ['Dema Immobiliare Srls - PI: 07130860484 - CREATED', 'PI'],
    ['P.IVA e CF 07130860484 - Cap. Soc.', 'P.IVA e CF'],
    ['REA 490389 – P.I. e C.F. 07130860484 – Tel', 'P.I. e C.F.'],
    ['Milano – Italia – CF e PI 07130860484 Sede', 'CF e PI'],
    ['P.IVA - C.F e n° ISCR. REG. IMPRESE DI FERRARA 07130860484 - Ruolo', 'words between label and number'],
    ['Contattami P.I.:07130860484 - N.R.:2', 'no space'],
    ['VAT number 07130860484', 'English label'],
    ['P.IVA 071 308 604 84', 'grouped digits'],
    ['P.IVA IT07130860484', 'prefixed after a label'],
    ['IT07130860484', 'prefixed, no label'],
  ])('%s (%s)', (text) => {
    expect(vats(`<footer>${text}</footer>`)).toEqual(['IT07130860484']);
  });

  it('a bare 11-digit number with no label is not a VAT number, nor is a bad checksum', () => {
    expect(vats('<p>Prezzo 07130860484</p>')).toEqual([]);
    expect(vats('<p>P.IVA 07130860485</p>')).toEqual([]);
    expect(vats('<p>Tel. 0577 998907</p>')).toEqual([]);
  });

  it('other countries need their prefix, and the number ends where its checksum does', () => {
    expect(vats('<p>USt-IdNr.: DE136695976</p><p>TVA FR40303265045</p><p>BTW NL004495445B01</p>')).toEqual([
      'DE136695976', 'FR40303265045', 'NL004495445B01',
    ]);
    expect(vats('<p>ATU13585627 · BE 0403.019.261 · PT501964843 · ESB12345674 · EL094259216</p>').sort()).toEqual(
      ['ATU13585627', 'BE0403019261', 'EL094259216', 'ESB12345674', 'PT501964843'],
    );
    expect(vats('<p>VAT DE136695976 Registergericht</p>')).toEqual(['DE136695976']);
    expect(vats('<p>DEUTSCHLAND 12345</p>')).toEqual([]);
  });

  it('keeps every number with the text around it, so a web designer\'s can be told apart', () => {
    const v = vatNumbersIn('Revivo S.r.l. P.IVA 07130860484 — Sito realizzato da Agenzia Web P.IVA 00743110157');
    expect(v.map((x) => x.value)).toEqual(['IT07130860484', 'IT00743110157']);
    expect(v[1]!.context).toContain('realizzato da Agenzia Web');
    expect(v[0]).toMatchObject({ country: 'IT', number: '07130860484' });
  });

  it('table cells never glue into one number, inline tags do join', () => {
    expect(vats('<table><tr><td>P.IVA 0713086</td><td>0484</td></tr></table>')).toEqual([]);
    expect(vats('<p>P.IVA <b>0713086</b><span>0484</span></p>')).toEqual(['IT07130860484']);
  });

  it('ignores scripts and styles', () => {
    expect(vats('<script>var piva="P.IVA 07130860484"</script>')).toEqual([]);
  });
});

describe('emails', () => {
  const emails = (body: string) => extractFormats(page(body), 'https://x.it/', ['emails']).emails;

  it('reads mailto links, text, and Cloudflare-protected addresses, lowercased, once', () => {
    // "info@x.it" XOR-encoded with key 0x42, as Cloudflare writes it.
    const cf = '42' + [...'info@x.it'].map((c) => (c.charCodeAt(0) ^ 0x42).toString(16).padStart(2, '0')).join('');
    expect(decodeCfEmail(cf)).toBe('info@x.it');
    expect(
      emails(
        `<a href="mailto:Info@Agenzia.it?subject=hi">scrivici</a> <p>info@agenzia.it, vendite@agenzia.it</p>` +
          `<a href="/cdn-cgi/l/email-protection#${cf}">[email protected]</a><span data-cfemail="${cf}"></span>`,
      ),
    ).toEqual(['info@agenzia.it', 'info@x.it', 'vendite@agenzia.it']);
  });

  it('a styled first letter joins; a neighbour glued on either side does not', () => {
    expect(emails('<p>Tel. +39 0122 907654 i<span>nfo@pinelli.it</span></p>')).toEqual(['info@pinelli.it']);
    expect(emails('<p><span>info@x.it</span><span>Tel</span></p>')).toEqual(['info@x.it']);
    expect(emails('<p><span>Email</span><span>info@x.it</span></p>')).toEqual(['info@x.it']);
    expect(emails('<p><a href="mailto:info@x.it">info@x.it</a><span>1550020</span>info@x.it</p>')).toEqual(['info@x.it']);
  });

  it('is not fooled by retina assets', () => {
    expect(emails('<p>logo@2x.png</p>')).toEqual([]);
  });
});

describe('phoneNumbers (libphonenumber)', () => {
  const phones = (body: string, url = 'https://x.it/') => extractFormats(page(body), url, ['phoneNumbers']).phoneNumbers;

  it('reads tel: links and printed numbers, as E.164', () => {
    expect(phones('<a href="tel:051%20123456">chiama</a><p>Tel. 0577 998907 · Cell: 347 1234567 · +39 02 1234 5678</p>')).toEqual([
      '+39051123456', '+390577998907', '+393471234567', '+390212345678',
    ]);
  });

  it('a VAT number or a codice fiscale is not a phone, whatever its "00" suggests', () => {
    expect(phones('<p>P.IVA: IT00652940164 - C.F: 00652940164. € 250000</p>')).toEqual([]);
    // 07130860484 is also a valid-looking Ancona landline (071): the page says it is a P.IVA.
    expect(phones('<p>Tel. 0577 998907 · P.IVA 07130860484</p>')).toEqual(['+390577998907']);
  });

  it('a national number needs the page\'s country: html lang, else the TLD, else its VAT number', () => {
    expect(phones('<p>Tel. 035 461515</p>', 'https://agenzia.com/')).toEqual([]);
    expect(extractFormats(`<html lang="it-IT"><body><p>Tel. 035 461515</p></body></html>`, 'https://agenzia.com/', ['phoneNumbers']).phoneNumbers).toEqual(['+39035461515']);
    expect(phones('<p>Tel. 035 461515 · P.IVA 00652940164</p>', 'https://agenzia.com/')).toEqual(['+39035461515']);
    expect(phones('<p>+49 30 901820</p>', 'https://agenzia.com/')).toEqual(['+4930901820']);
  });

  it('never reads across a block boundary', () => {
    expect(phoneNumbersIn([], '035\n461515', 'IT')).toEqual([]);
  });
});

describe('links', () => {
  it('absolute http(s), fragment dropped, base href honoured, once each', () => {
    const r = extractFormats(
      page('<base href="https://x.it/sub/"><a href="contatti">a</a><a href="contatti#map">b</a><a href="mailto:a@x.it">m</a><a href="https://y.com/">y</a>'),
      'https://x.it/',
      ['links'],
    );
    expect(r.links).toEqual(['https://x.it/sub/contatti', 'https://y.com/']);
  });

  it('only what was asked for, and nothing from an empty page', () => {
    expect(extractFormats(page('<p>P.IVA 07130860484</p>'), 'https://x.it/', ['links'])).toEqual({ links: [] });
    expect(extractFormats('', 'https://x.it/', ['vatNumbers'])).toEqual({});
    expect(extractFormats(page('x'), 'https://x.it/', ['markdown'])).toEqual({});
  });
});
