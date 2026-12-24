// The one HTTP client for both sidecars (Scrapling, Camoufox): JSON POST, a
// client deadline, error bodies surfaced, and a circuit breaker.
//
// The breaker trips ONLY on "there is no such service" — DNS failure or a
// refused/unroutable connection, which fail in milliseconds — never on a
// timeout or an HTTP error. A slow or busy sidecar is present and working;
// tripping on that once demoted LinkedIn to the datacenter IP for minutes.
// While open, calls fail immediately so the router falls through to the other
// sidecar (or the local markdown renderer) without paying a dial per call.
// The cooldown is short on purpose: every minute open is a minute degraded.
//
// No retries of a request that may have been sent, ever: a form submission
// behind a lost response may still have happened. The one thing tried again is a
// connection a replica REFUSED (it is restarting): nothing left this process, so
// a spreading client asks the next replica, and the breaker trips only when every
// replica refuses.

import { resolve4, resolve6 } from 'node:dns/promises';
import { sidecarDispatcher } from './http.js';

export class SidecarError extends Error {
  constructor(
    message: string,
    /** HTTP status when the sidecar answered; undefined for transport failures. */
    readonly status?: number,
    /** The sidecar's parsed FastAPI `detail` (e.g. `{message, retryable}`), else the parsed body. */
    readonly detail?: unknown,
  ) {
    super(message);
  }
}

function parseDetail(text: string): unknown {
  try {
    const parsed = JSON.parse(text) as unknown;
    return parsed && typeof parsed === 'object' && 'detail' in parsed ? (parsed as { detail: unknown }).detail : parsed;
  } catch {
    return undefined;
  }
}

const UNREACHABLE_CODES = new Set([
  'ENOTFOUND',
  'ECONNREFUSED',
  'EAI_AGAIN',
  'EHOSTUNREACH',
  'ENETUNREACH',
  'ERR_INVALID_URL',
]);

/** Does this error mean "no such service" (as opposed to busy or slow)? */
export function isUnreachable(err: unknown): boolean {
  let cur: unknown = err;
  for (let depth = 0; cur && depth < 5; depth++) {
    const code = (cur as { code?: unknown }).code;
    if (typeof code === 'string' && UNREACHABLE_CODES.has(code)) return true;
    cur = (cur as { cause?: unknown }).cause;
  }
  return false;
}

export const BREAKER_COOLDOWN_MS = 60_000;

// Replica spreading. Railway's private DNS returns one AAAA per replica, but
// fetch resolves once and keeps reusing that connection, so every call landed
// on the FIRST replica (2026-10-05: 4 parallel forms on 2 replicas queued on
// one; the other sat idle). A spreading client resolves the host itself and
// sends each call to the replica with the fewest calls in flight, leaving out
// the ones that refused a connection within the last REPLICA_DOWN_MS.
const SPREAD_DNS_TTL_MS = 30_000;
const REPLICA_DOWN_MS = 15_000;
const downUntil = new Map<string, number>();
const isUp = (ip: string) => (downUntil.get(ip) ?? 0) <= Date.now();
const spreadCache = new Map<string, { at: number; ips: string[] }>();
const inFlight = new Map<string, number>();

// One lookup at a time per host. A failed one keeps the last addresses known: an
// empty answer would send a pinned call to a replica that does not hold its state.
const lookups = new Map<string, Promise<string[]>>();

function replicaIps(host: string): Promise<string[]> | string[] {
  const hit = spreadCache.get(host);
  if (hit && Date.now() - hit.at < SPREAD_DNS_TTL_MS) return hit.ips;
  let lookup = lookups.get(host);
  if (!lookup) {
    lookup = resolveIps(host)
      .then((ips) => {
        if (ips.length) spreadCache.set(host, { at: Date.now(), ips });
        return ips.length ? ips : (hit?.ips ?? []);
      })
      .finally(() => lookups.delete(host));
    lookups.set(host, lookup);
  }
  return lookup;
}

async function resolveIps(host: string): Promise<string[]> {
  // IPv4 first: the sidecars bind 0.0.0.0, so their AAAA addresses refuse
  // connections (2026-10-05: ECONNREFUSED on every spread call).
  for (const resolve of [resolve4, resolve6]) {
    try {
      const ips = await resolve(host);
      if (ips.length) return ips.sort();
    } catch {
      // try the next family
    }
  }
  return [];
}

type Target = {
  url: string;
  release: () => void;
  /** Record that this replica refused the connection; true when another one is worth trying. */
  refused: () => boolean;
};

const only = (url: string): Target => ({ url, release: () => {}, refused: () => false });

/** The replica to call; the base URL when the host does not resolve to several
 *  replicas (local dev, a single replica). */
export async function pickReplica(base: string): Promise<Target> {
  const parsed = new URL(base);
  const ips = parsed.hostname.endsWith('.railway.internal') ? await replicaIps(parsed.hostname) : [];
  if (ips.length < 2) return only(base);
  const up = ips.filter(isUp);
  const ip = (up.length ? up : ips).reduce((best, cur) => ((inFlight.get(cur) ?? 0) < (inFlight.get(best) ?? 0) ? cur : best));
  inFlight.set(ip, (inFlight.get(ip) ?? 0) + 1);
  parsed.hostname = ip.includes(':') ? `[${ip}]` : ip;
  let released = false;
  return {
    url: parsed.toString(),
    release: () => {
      if (released) return;
      released = true;
      inFlight.set(ip, Math.max(0, (inFlight.get(ip) ?? 1) - 1));
    },
    refused: () => {
      downUntil.set(ip, Date.now() + REPLICA_DOWN_MS);
      return ips.some(isUp);
    },
  };
}

/** The replica a KEY is pinned to: stateful calls (web_session, web_spa_fetch) must
 *  reach the replica holding their state. A stable hash over the sorted replica IPs, so
 *  the pin holds while the replica set does; when it changes, the session is
 *  simply not found there and the caller starts a new one. */
export async function pickReplicaFor(base: string, key: string): Promise<string> {
  const parsed = new URL(base);
  const ips = parsed.hostname.endsWith('.railway.internal') ? await replicaIps(parsed.hostname) : [];
  if (ips.length < 2) return base;
  let h = 2166136261;
  for (let i = 0; i < key.length; i++) h = Math.imul(h ^ key.charCodeAt(i), 16777619) >>> 0;
  const ip = ips[h % ips.length]!;
  parsed.hostname = ip.includes(':') ? `[${ip}]` : ip;
  return parsed.toString();
}

/** Tests only. */
export function resetSpread(): void {
  spreadCache.clear();
  inFlight.clear();
  downUntil.clear();
  lookups.clear();
}

export type SidecarClient = {
  readonly name: string;
  /** POST JSON; `clientTimeoutMs` is the socket deadline, not the sidecar's own. */
  post<T>(path: string, body: unknown, clientTimeoutMs: number, opts?: { affinity?: string }): Promise<T>;
  /** False while the breaker is open. */
  available(): boolean;
  /** Close the breaker (tests). */
  reset(): void;
};

export function createSidecar(opts: {
  name: string;
  url: () => string | undefined;
  /** Build the sidecar's own error class, so callers can still `instanceof`. */
  error: (message: string, status?: number, detail?: unknown) => SidecarError;
  onTrip?: (reason: string) => void;
  /** Spread calls across the host's replicas (pickReplica). */
  spread?: boolean;
}): SidecarClient {
  const { name } = opts;
  let openUntil = 0;
  const available = () => Date.now() >= openUntil;

  return {
    name,
    available,
    reset: () => {
      openUntil = 0;
    },
    async post<T>(path: string, body: unknown, clientTimeoutMs: number, callOpts?: { affinity?: string }): Promise<T> {
      const base = opts.url();
      if (!base) throw opts.error(`${name.toUpperCase()}_URL is not configured`);
      if (!available()) {
        throw opts.error(`${name} ${path} skipped: breaker open (unreachable within the last ${BREAKER_COOLDOWN_MS / 1000}s)`);
      }

      const signal = AbortSignal.timeout(clientTimeoutMs);
      let target: Target;
      let response: Response;
      for (;;) {
        // A pinned call has one possible replica; its restart must not cut off
        // the others through the breaker, so it is reported and nothing more.
        const pinned = callOpts?.affinity ? await pickReplicaFor(base, callOpts.affinity) : undefined;
        target = pinned ? only(pinned) : opts.spread ? await pickReplica(base) : only(base);
        try {
          response = await fetch(new URL(path, target.url), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal,
            dispatcher: sidecarDispatcher,
          } as RequestInit);
          break;
        } catch (err) {
          target.release();
          const reason = err instanceof Error ? err.message : String(err);
          const cause = (err as { cause?: { code?: string } }).cause?.code;
          if (isUnreachable(err)) {
            if (target.refused()) continue;
            if (!pinned || pinned === base) {
              const firstTrip = available();
              openUntil = Date.now() + BREAKER_COOLDOWN_MS;
              if (firstTrip) opts.onTrip?.(cause ? `${reason} (${cause})` : reason);
            }
          }
          throw opts.error(`${name} ${path} unreachable: ${reason}${cause ? ` (${cause})` : ''}`);
        }
      }

      try {
        if (!response.ok) {
          const text = await response.text().catch(() => '');
          throw opts.error(`${name} ${path} HTTP ${response.status}: ${text.slice(0, 300)}`, response.status, parseDetail(text));
        }
        return (await response.json()) as T;
      } finally {
        target.release();
      }
    },
  };
}
