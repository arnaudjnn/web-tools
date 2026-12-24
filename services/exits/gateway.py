"""A private gateway to proxies that limit how often, or on how many servers, you log in.

Some flat-fee proxies answer 407 to a valid login when an account uses too many servers,
while a server already in use keeps accepting. Browsers on several replicas, each logging
in by itself and again after every deploy, run into that. So one small service owns the
login, and the browsers use it as a plain proxy without credentials.

- UPSTREAMS is a list of proxy URLs. Each one is served on its own port, the first on
  FIRST_PORT, always the same one: a restart goes back to the same servers, and nothing
  ever searches for another.
- After a refusal (402 or 407), a server that has not accepted us yet is not asked for
  PAUSE_S. Servers in use go on. Callers get `503` with `Retry-After` at once.
- Only one first login is in flight at a time; the others wait for its answer.

It also lets a browser use what it cannot by itself: a proxy that takes a login over TLS.
Standard library only. Keep it on a private network: it asks its callers for no login.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import ssl
import time
from dataclasses import dataclass, field
from urllib.parse import unquote

log = logging.getLogger("exits")

_URL = re.compile(r"^(https?)://(?:([^:@/]+):([^@]+)@)?([^@/:]+):(\d+)/?$")
_STATUS = re.compile(rb"^HTTP/1\.[01] (\d{3})")
_HOP = (b"proxy-authorization:", b"proxy-connection:", b"connection:")
HEAD_LIMIT = 65536
CONNECT_S = 6  # under the 8 s a caller gives its own check
ANSWER_S = 30
WARM_TARGET = "example.com:443"


@dataclass
class Upstream:
    host: str
    port: int
    tls: bool
    auth: bytes = field(repr=False)
    in_use_since: float | None = None  # when it first accepted us; None: a new login
    accepted: int = 0
    refused: int = 0


def parse(url: str) -> Upstream:
    m = _URL.match(url.strip())
    if not m:  # never echo it: it holds credentials
        raise ValueError("UPSTREAMS must be proxy URLs: https://user:pass@host:port, separated by commas")
    scheme, user, password, host, port = m.groups()
    auth = base64.b64encode(f"{unquote(user)}:{unquote(password)}".encode()) if user else b""
    return Upstream(host, int(port), scheme == "https", auth)


def with_auth(head: bytes, auth: bytes) -> bytes:
    """The client's request head with our login and none of its own. A plain-HTTP request
    is made the only one on its connection: the next would go upstream without a login."""
    first, *rest = head.split(b"\r\n")
    kept = [line for line in rest if line and not line.lower().startswith(_HOP)]
    if not first.upper().startswith(b"CONNECT "):
        kept.append(b"Connection: close")
    if auth:
        kept.append(b"Proxy-Authorization: Basic " + auth)
    return b"\r\n".join([first, *kept, b"", b""])


def unavailable(reason: str, retry_after_s: float) -> bytes:
    body = json.dumps({"error": "exit_unavailable", "reason": reason}).encode()
    return (f"HTTP/1.1 503 Service Unavailable\r\nRetry-After: {max(1, round(retry_after_s))}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


class Gateway:
    def __init__(self, upstreams: list[Upstream], pause_s: float = 600, verify_tls: bool = True, clock=time.monotonic):
        self.upstreams, self.pause_s, self.clock = upstreams, pause_s, clock
        self.paused_until = 0.0
        self._first_login = asyncio.Lock()
        self._tls = ssl.create_default_context()
        if not verify_tls:  # only the hop to the proxy; the site's own TLS is the caller's
            self._tls.check_hostname = False
            self._tls.verify_mode = ssl.CERT_NONE

    def status(self) -> dict:
        now = self.clock()
        return {"paused_for_s": max(0, round(self.paused_until - now)),
                "upstreams": [{"host": u.host, "in_use_s": None if u.in_use_since is None else round(now - u.in_use_since),
                               "accepted": u.accepted, "refused": u.refused} for u in self.upstreams]}

    async def ask(self, u: Upstream, head: bytes):
        """Send one request head. (reader, writer, its answer so far) when the proxy takes
        our login, else the 503 for the caller."""
        if u.in_use_since is not None:
            return await self._ask(u, head)
        async with self._first_login:
            wait = self.paused_until - self.clock()
            if u.in_use_since is None and wait > 0:
                return unavailable("waiting after a refused login", wait)
            return await self._ask(u, head)

    async def _ask(self, u: Upstream, head: bytes):
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                u.host, u.port, limit=HEAD_LIMIT, ssl=self._tls if u.tls else None), CONNECT_S)
            writer.write(with_auth(head, u.auth))
            await writer.drain()
            answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), ANSWER_S)
            status = int(_STATUS.match(answer).group(1))
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, AttributeError) as e:
            if writer:
                writer.close()
            log.warning("%s did not answer (%s)", u.host, type(e).__name__)
            return unavailable("the proxy did not answer", 30)
        if status in (402, 407):
            writer.close()
            u.refused += 1
            u.in_use_since = None
            self.paused_until = self.clock() + self.pause_s
            log.warning("%s refused our login (%d); no new login for %d s", u.host, status, self.pause_s)
            return unavailable(f"the proxy answered {status}", self.pause_s)
        if u.in_use_since is None:
            u.in_use_since = self.clock()
            log.info("%s accepted our login", u.host)
        u.accepted += 1
        return reader, writer, answer

    async def serve(self, u: Upstream, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), ANSWER_S)
            asked = await self.ask(u, head)
            if isinstance(asked, bytes):
                writer.write(asked)
                await writer.drain()
                return
            up_reader, up, answer = asked
            writer.write(answer)
            await writer.drain()
            both = [asyncio.create_task(_pipe(up_reader, writer)), asyncio.create_task(_pipe(reader, up))]
            _, rest = await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
            for t in rest:
                t.cancel()
            await asyncio.gather(*both, return_exceptions=True)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass  # this one connection; the gateway goes on
        finally:
            for w in (writer, up):
                if w is not None:
                    w.close()

    async def health(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            body = json.dumps(self.status()).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            await writer.drain()
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    async def warm(self) -> None:
        """Take the first server's login at the start, so the logs say at once if it works."""
        asked = await self.ask(self.upstreams[0], f"CONNECT {WARM_TARGET} HTTP/1.1\r\nHost: {WARM_TARGET}\r\n\r\n".encode())
        if not isinstance(asked, bytes):
            asked[1].close()


async def listen(handler, port: int, host: str | None = None) -> asyncio.Server:
    """On IPv4 and IPv6 (host None): a private network may use either."""
    return await asyncio.start_server(handler, host, port, limit=HEAD_LIMIT)


async def main() -> None:
    env = os.environ
    upstreams = [parse(u) for u in env.get("UPSTREAMS", "").split(",") if u.strip()]
    if not upstreams:
        raise SystemExit("UPSTREAMS is empty: set at least one proxy URL")
    gateway = Gateway(upstreams, float(env.get("PAUSE_S", "600")), env.get("VERIFY_UPSTREAM_TLS", "true").lower() != "false")
    first = int(env.get("FIRST_PORT", "8101"))
    servers = [await listen(gateway.health, int(env["PORT"]))]
    for i, u in enumerate(upstreams):
        servers.append(await listen(lambda r, w, u=u: gateway.serve(u, r, w), first + i))
        log.info("port %d -> %s", first + i, u.host)
    await gateway.warm()
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(main())
