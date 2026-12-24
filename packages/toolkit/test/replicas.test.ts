import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const resolve4 = vi.fn();
vi.mock('node:dns/promises', () => ({ resolve4: (...a: unknown[]) => resolve4(...a), resolve6: vi.fn(async () => []) }));

const { resetSpread } = await import('../src/sidecar.js');
const { camoufox, camoufoxRecycle, camoufoxRender, camoufoxSession, camoufoxSpaFetch } = await import('../src/camoufox.js');
const { Config } = await import('../src/config.js');
const { refused } = await import('./sidecars.js');

const IPS = ['10.0.0.1', '10.0.0.2', '10.0.0.3'];

/** Replies per replica IP; `down` replicas refuse the connection. */
function replicas(down: string[] = []) {
  const asked: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: URL) => {
    asked.push(`${input.hostname}${input.pathname}`);
    await new Promise((r) => setTimeout(r, 5));
    if (down.includes(input.hostname)) throw refused();
    return Response.json({ ok: true, status: 200, url: 'u', html: '', text: '' });
  }));
  return asked;
}

beforeEach(() => {
  resetSpread();
  camoufox.reset();
  resolve4.mockResolvedValue([...IPS]);
  vi.spyOn(Config.camoufox, 'url', 'get').mockReturnValue('http://camoufox.railway.internal:8000');
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const render = () => camoufoxRender({ url: 'https://a.it/' });

describe('replica failover', () => {
  it('parallel renders go to different replicas', async () => {
    const asked = replicas();
    await Promise.all([render(), render(), render()]);
    expect(new Set(asked).size).toBe(3);
  });

  it('a restarting replica costs neither the call nor the breaker, and is left out for a while', async () => {
    const asked = replicas(['10.0.0.1']);
    await render();
    expect(asked).toEqual(['10.0.0.1/render', '10.0.0.2/render']);
    await render();
    expect(asked).toHaveLength(3);
    expect(camoufox.available()).toBe(true);
  });

  it('trips the breaker once every replica refuses', async () => {
    const asked = replicas(IPS);
    await expect(render()).rejects.toThrow(/unreachable.*ECONNREFUSED/);
    expect(asked).toHaveLength(3);
    expect(camoufox.available()).toBe(false);
  });

  it('never sends twice what may have been received', async () => {
    const lost = vi.fn(async () => {
      throw Object.assign(new TypeError('fetch failed'), { cause: { code: 'UND_ERR_SOCKET' } });
    });
    vi.stubGlobal('fetch', lost);
    await expect(render()).rejects.toThrow(/UND_ERR_SOCKET/);
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it('a pinned call is not moved off its replica, and its restart does not cut off the others', async () => {
    const asked = replicas(IPS);
    await expect(camoufoxSession({ session: 'bdp' })).rejects.toThrow(/ECONNREFUSED/);
    expect(asked).toHaveLength(1);
    expect(camoufox.available()).toBe(true);
  });
});

describe('the warmed Akamai page', () => {
  it('stays pinned when a DNS refresh fails', async () => {
    const asked = replicas();
    const spa = () => camoufoxSpaFetch({ baseUrl: 'https://spa.it', path: '/api' });
    await spa();
    vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 60_000);
    resolve4.mockRejectedValue(new Error('SERVFAIL'));
    await spa();
    expect(asked[1]).toBe(asked[0]);
  });

  it('every spa-fetch for a page, and the recycle, reach the replica that holds it', async () => {
    const asked = replicas();
    const spa = () => camoufoxSpaFetch({ baseUrl: 'https://spa.it', warmPath: '/w', path: '/api' });
    await Promise.all([spa(), spa(), render(), spa()]);
    const spaHosts = new Set(asked.filter((a) => a.endsWith('/spa-fetch')).map((a) => a.split('/')[0]));
    expect(spaHosts.size).toBe(1);
    expect(await camoufoxRecycle()).toMatchObject({ ok: true });
    expect(asked.at(-1)).toBe(`${[...spaHosts][0]}/recycle`);
  });
});
