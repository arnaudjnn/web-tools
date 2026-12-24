# Proxies

web-tools works with any HTTP proxy. A provider is only configuration: this page is the one
place where providers are named, and a test keeps it that way.

## The default exit

Set `PROXY_URL` on Camoufox (Italian sources, forms, sessions) and on Scrapling (`stealth`).

| Your proxy | `PROXY_URL` |
|---|---|
| Plain | `http://user:pass@host:3128`, or `http://host:3128` when it needs no login |
| Takes a country and a session in the password | `http://user:pass_country-{country:IT}_session-{session}_lifetime-60@host:1000` |
| Takes them in the user name | `http://user-cc-{country:IT}-sid-{session}:pass@host:1000` |

- `{country:IT}` is Italy unless the caller asks for another country. `{country}` alone is
  empty unless they do.
- `{session}` is 10 letters and digits. The same value keeps the same IP, which logins and
  forms need. Without it, a rotating provider changes IP on every request.
- Special characters in the user name or password are percent-encoded, as in any URL.
- SearXNG's `PROXY_URL` is passed to it as it is, with no placeholders.

## More exits

`EXITS` on Camoufox names others, for `web_session`'s `proxy` field:

```json
{"flat": ["http://10.0.0.5:8101", "http://10.0.0.5:8102"], "main": "default"}
```

- A list is several addresses of one exit. A session closed and opened again under the same
  name takes the next one, which is how a caller changes IP when a site blocks it.
- `"default"` as a value is another name for `PROXY_URL`.
- An exit that refuses (402, 407, 429, 503) or does not answer gives
  `error: "exit_unavailable: …"` and `retry_after_s`, before any site is contacted.

`SEARCH_EXITS=default,flat` on Tools is the order in which `yahoo-it` tries them. An
unavailable exit is skipped until its time is up.

Yahoo refuses an address after a few searches, so put an exit that changes address by itself
first. `default` is one when its URL has `{session}`: each search is then one plain GET of about
65 KB from a new address, so even a per-GB price is small (1,000 searches are 65 MB).

## A proxy that limits logins: `services/exits`

Some proxies refuse a valid login when an account uses many servers, or logs in often. Several
browser replicas, each logging in by itself and again after every deploy, run into that. This
small optional service owns the login, and the browsers use it as a plain proxy:

| Variable | Meaning |
|---|---|
| `UPSTREAMS` | Proxy URLs, separated by commas: `https://user:pass@host-a:89,https://user:pass@host-b:89` |
| `FIRST_PORT` | The first upstream's port (default 8101); the next ones follow |
| `PAUSE_S` | After a refusal, seconds without any new login (default 600) |
| `VERIFY_UPSTREAM_TLS` | `false` for a proxy whose certificate names another host |
| `PORT` | `GET /healthz`: servers in use, refusals, and any pause |

- One port is always the same server, so a restart goes back to it. Two servers are enough.
- A server in use keeps working while a new one is refused.
- It asks its callers for no login: one replica, on a private network, never public.
- It also opens to browsers any proxy they cannot use by themselves, such as one that takes a
  login over TLS.

Then `EXITS={"flat": ["http://exits.internal:8101", "http://exits.internal:8102"]}` on Camoufox.

## Providers we have used

**Evomi** (residential, per GB): options go in the password, as in the second row above. The
session id is 6 to 10 alphanumerics; `_lifetime-` is at most 1440 minutes; `_hardsession-`
keeps an IP longer and takes no lifetime. Out of credit, it answers 402.

**NordVPN** (flat fee, datacenter): HTTPS proxies on port 89 of its servers, with the *service*
credentials. The certificate does not name the server. It sometimes answers 407 to valid
credentials, for some minutes, on servers we have not used recently, while a server already in
use keeps accepting. The exact rule is not documented for proxies, so do not log in to many
servers in a row.
