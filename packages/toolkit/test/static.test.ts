import { describe, expect, it } from 'vitest';
import { isDeadSite, MIN_STATIC_TEXT, staticUsable, visibleText } from '../src/static.js';

const p = (html: string, over = {}) => ({ status: 200, url: 'https://a.it/', html, size: html.length, challenged: false, ...over });
const words = 'Vendita appartamenti e ville in provincia. '.repeat(Math.ceil(MIN_STATIC_TEXT / 40));

describe('staticUsable', () => {
  it('a server-rendered page is the page', () => {
    expect(staticUsable(p(`<html><body><p>${words}</p></body></html>`))).toBe(true);
  });
  it('a shell is not: scripts, styles and JSON blobs are not text', () => {
    const shell = `<div id="__next"></div><script>${'x'.repeat(50_000)}</script><style>${'a{}'.repeat(500)}</style><noscript>Please enable JavaScript</noscript>`;
    expect(visibleText(shell)).toBe('');
    expect(staticUsable(p(shell))).toBe(false);
  });
  it('an error status, a redirect loop or a challenge is not', () => {
    const html = `<p>${words}</p>`;
    expect(staticUsable(p(html, { status: 403 }))).toBe(false);
    expect(staticUsable(p(html, { status: 503, challenged: true }))).toBe(false);
    expect(staticUsable(p(html, { challenged: true }))).toBe(false);
    expect(staticUsable(p(''))).toBe(false);
  });
});

describe('isDeadSite', () => {
  it('only a name that does not resolve', () => {
    expect(isDeadSite('[static] curl: (6) Could not resolve host: gone.it')).toBe(true);
    expect(isDeadSite('[static] curl: (28) Operation timed out')).toBe(false);
    expect(isDeadSite('[static] curl: (35) SSL connect error')).toBe(false);
  });
});
