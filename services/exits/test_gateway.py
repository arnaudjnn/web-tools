"""gateway.py against fake proxies on loopback, with a fake clock."""
import asyncio
import json
import unittest

import gateway


class FakeProxy:
    """Answers each request head with `status`, then echoes. Keeps the heads it saw."""

    def __init__(self, status=200, delay=0.0):
        self.status, self.delay, self.heads = status, delay, []

    async def start(self):
        self.server = await gateway.listen(self._serve, 0, "127.0.0.1")
        port = self.server.sockets[0].getsockname()[1]
        return gateway.parse(f"http://us%40er:s3cret@127.0.0.1:{port}")

    async def _serve(self, reader, writer):
        self.heads.append(await reader.readuntil(b"\r\n\r\n"))
        await asyncio.sleep(self.delay)
        writer.write(b"HTTP/1.1 %d X\r\n\r\n" % self.status)
        while data := await reader.read(1024):
            writer.write(data)
        writer.close()


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 1000.0
        self.servers = []

    async def asyncTearDown(self):
        for s in self.servers:
            s.close()

    async def gate(self, *proxies):
        gw = gateway.Gateway([await p.start() for p in proxies], pause_s=600, clock=lambda: self.now)
        self.servers += [p.server for p in proxies]
        ports = []
        for u in gw.upstreams:
            s = await gateway.listen(lambda r, w, u=u: gw.serve(u, r, w), 0, "127.0.0.1")
            self.servers.append(s)
            ports.append(s.sockets[0].getsockname()[1])
        return gw, ports

    async def ask(self, port, head=b"CONNECT a.test:443 HTTP/1.1\r\nHost: a.test:443\r\n\r\n", send=b""):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(head)
        answer = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
        echoed = b""
        if send:
            w.write(send)
            echoed = await asyncio.wait_for(r.readexactly(len(send)), 5)
        w.close()
        return answer, echoed

    async def test_it_adds_the_login_and_pipes_the_tunnel(self):
        proxy = FakeProxy()
        _, (port,) = await self.gate(proxy)
        answer, echoed = await self.ask(
            port, b"CONNECT a.test:443 HTTP/1.1\r\nHost: a.test:443\r\nProxy-Authorization: Basic leak\r\n\r\n", b"hello")
        self.assertTrue(answer.startswith(b"HTTP/1.1 200"))
        self.assertEqual(echoed, b"hello")
        self.assertIn(b"Proxy-Authorization: Basic dXNAZXI6czNjcmV0\r\n", proxy.heads[0])  # us@er:s3cret
        self.assertNotIn(b"leak", proxy.heads[0])

    async def test_a_refusal_pauses_new_logins_and_says_for_how_long(self):
        one, two = FakeProxy(407), FakeProxy(200)
        gw, ports = await self.gate(one, two)
        answer, _ = await self.ask(ports[0])
        self.assertTrue(answer.startswith(b"HTTP/1.1 503"))
        self.assertIn(b"Retry-After: 600\r\n", answer)
        self.now += 200
        for port in ports:  # neither the refused server nor a new one is asked
            self.assertIn(b"Retry-After: 400\r\n", (await self.ask(port))[0])
        self.assertEqual((len(one.heads), len(two.heads)), (1, 0))
        self.assertEqual(gw.status()["paused_for_s"], 400)
        self.now += 401
        self.assertTrue((await self.ask(ports[1]))[0].startswith(b"HTTP/1.1 200"))

    async def test_a_server_in_use_goes_on_while_another_is_refused(self):
        one, two = FakeProxy(200), FakeProxy(407)
        _, ports = await self.gate(one, two)
        await self.ask(ports[0])
        await self.ask(ports[1])
        self.assertTrue((await self.ask(ports[0]))[0].startswith(b"HTTP/1.1 200"))

    async def test_a_server_in_use_that_starts_refusing_is_left_alone(self):
        proxy = FakeProxy(200)
        _, (port,) = await self.gate(proxy)
        await self.ask(port)
        proxy.status = 407
        await self.ask(port)
        await self.ask(port)
        self.assertEqual(len(proxy.heads), 2)

    async def test_callers_arriving_together_cost_one_refused_login(self):
        proxy = FakeProxy(407, delay=0.05)
        _, (port,) = await self.gate(proxy)
        answers = await asyncio.gather(*(self.ask(port) for _ in range(10)))
        self.assertTrue(all(a.startswith(b"HTTP/1.1 503") for a, _ in answers))
        self.assertEqual(len(proxy.heads), 1)

    async def test_the_sites_own_error_is_not_a_refusal(self):
        proxy = FakeProxy(502)
        gw, (port,) = await self.gate(proxy)
        self.assertTrue((await self.ask(port))[0].startswith(b"HTTP/1.1 502"))
        self.assertEqual(gw.status()["paused_for_s"], 0)

    async def test_a_proxy_that_is_down_is_a_503_and_no_pause(self):
        proxy = FakeProxy()
        gw, (port,) = await self.gate(proxy)
        proxy.server.close()
        await proxy.server.wait_closed()
        self.assertIn(b"Retry-After: 30\r\n", (await self.ask(port))[0])
        self.assertEqual(gw.status()["paused_for_s"], 0)

    async def test_plain_http_is_one_request_per_connection(self):
        head = gateway.with_auth(b"GET http://a.test/ HTTP/1.1\r\nHost: a.test\r\nConnection: keep-alive\r\n\r\n", b"eA==")
        self.assertEqual(head, b"GET http://a.test/ HTTP/1.1\r\nHost: a.test\r\nConnection: close\r\nProxy-Authorization: Basic eA==\r\n\r\n")

    async def test_health_and_errors_never_show_the_login(self):
        proxy = FakeProxy()
        gw, _ = await self.gate(proxy)
        await gw.warm()
        s = await gateway.listen(gw.health, 0, "127.0.0.1")
        self.servers.append(s)
        r, w = await asyncio.open_connection("127.0.0.1", s.sockets[0].getsockname()[1])
        w.write(b"GET /healthz HTTP/1.1\r\n\r\n")
        raw = await asyncio.wait_for(r.read(), 5)
        body = json.loads(raw.split(b"\r\n\r\n", 1)[1])
        self.assertEqual((body["upstreams"][0]["accepted"], body["upstreams"][0]["refused"]), (1, 0))
        self.assertNotIn("s3cret", raw.decode() + repr(gw.upstreams))
        with self.assertRaises(ValueError) as e:
            gateway.parse("https://user:s3cret@host-without-port")
        self.assertNotIn("s3cret", str(e.exception))


if __name__ == "__main__":
    unittest.main()
