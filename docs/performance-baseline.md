---
title: "Auth-path performance baseline"
description: "The measured statement budget and wall time of the authentication path, and how to re-run the benchmark."
---

Every request that is not on an unprotected prefix passes through `AuthMiddleware.dispatch`.
Whatever that costs is paid by every API call and every UI navigation, so it is the budget the
rest of the authentication work is held against.

This page records the measured baseline (issue #305) and states the budget derived from it.
[Artifact downloads](#artifact-downloads) covers proxied artifact throughput (issue #152).

> **The budget: no change may raise the per-request statement counts in the table below.**
> A change that needs more per-request data must fit it into the existing statements — widen the
> `load_only` in `UserRepository.get_profile` — or cache it. It may not add a query.
> The budget is enforced by `mlflow_oidc_auth/tests/perf/test_auth_path_baseline.py`, which
> asserts the counts exactly: a regression *and* a silent improvement both fail, so the number
> has to change in a diff, deliberately.

## Running the benchmark

```bash
# SQLite (default), full matrix
python scripts/bench_auth_path.py

# PostgreSQL
python scripts/bench_auth_path.py --db-uri postgresql+psycopg2://user@host:5432/db

# Just the statement counts, as a test
pytest mlflow_oidc_auth/tests/perf/test_auth_path_baseline.py
```

`--users`, `--groups`, `--scenarios`, `--iterations` and `--json` narrow or redirect a run;
`--help` lists them. The script exits non-zero if any scenario's statement count varies between
iterations, since a varying count is not a usable budget.

## What is measured

Four scenarios are driven end to end through a real `AuthMiddleware`, in a minimal ASGI app with
the same middleware order as `app.py`. MLflow's Flask application is not mounted — this is the
cost of authentication, not of MLflow.

| Scenario | What it represents |
|---|---|
| `unprotected` | A path on an unprotected prefix (`/health`, `/oidc/ui`, `/static-files`, …). The floor. |
| `session` | The browser path — a signed session cookie, as set by the OIDC callback. |
| `bearer` | The API path — an RS256 JWT validated against a warm JWKS cache. |
| `basic` | Username/password, as used by MLflow CLI clients and service accounts. |

Two units are reported:

- **SQL statements per request** — the round-trip count. Against a remote database this dominates,
  and it is the number the budget is written in. It is dialect-independent: the count comes from
  the SQLAlchemy loader strategy, not from the driver, which is why SQLite and PostgreSQL agree
  below.
- **Wall time** — median and p95 over 200 iterations, measured at the ASGI boundary. This is
  hardware- and dialect-specific and is recorded for orientation, not as a contract. Both
  databases here are local, so the numbers understate a production round trip.

Bearer measurements exclude the JWKS network fetch, matching steady state in production where the
key set is cached for `OIDC_JWKS_CACHE_TTL_SECONDS`. Signature verification is real.

A token whose keys are cached is validated inline on the event loop (CPU only, no file or network
access), so a slow or hung IdP never delays it. A request that finds the keys' fetch already in
flight awaits it asynchronously, holding no thread, then validates inline against what it cached.
Only the request that has to *start* a fetch (the first, claimed on the loop so a burst cannot all
dispatch) runs on a dedicated pool of 8 threads (`mlflow-oidc-bearer-auth`), keeping the
synchronous HTTP off the loop (#244). That is at most one validation per key, so the pool is
rarely busy. A token that could not be judged because its keys could not be had (the pool and
its queue of 64 are full, the fetch failed or timed out, or a wait for another caller's fetch ran
out) gets a retryable `503 TEMPORARILY_UNAVAILABLE` with `Retry-After`, not a 401, and is never
admitted unvalidated; bad, expired and tampered tokens stay 401. A cluster's CA and service-account token are read only when a fetch
actually happens, not on a cache hit.
On a miss the fetch is single-flight per key: one IdP request however many requests miss at once.
A refresh after a bad signature or an unknown `kid` only accepts keys from a fetch that began after
it asked, a burst of them shares one fetch, and at most one refresh fetch per key starts every 5
seconds, so a token with a valid issuer and a bad signature (or an invented `kid`) cannot make the
server hit the IdP on every request. The cached keys stay in place until a fetch replaces them. The
window starts with any refresh fetch, successful or failed.

One rule decides a signature failure: **a token is a 401 only when a key set fetched after the
request began still rejects it, or when it provably was not signed by a key rotated since the held keys
were fetched.** Inside the window the refresh is suppressed and the held keys may predate a rotation, so a
token they reject is answered with the retryable `503 TEMPORARILY_UNAVAILABLE` and `Retry-After`
(nothing is granted) only if its `iat` or `nbf` is within 60 seconds (clock skew) of the key fetch or later, or its `kid`
is unknown to them and it has no readable `iat`/`nbf`. A token whose time claims are all more than 60
seconds before the fetch (an unknown `kid` is then a retired key), or a known `kid` with no
`iat`/`nbf` at all, is a 401 at once. Once the window allows a refresh, a
key set fetched after the request rejecting the token is the verdict, a 401. Fetches stay bounded at
one per key per window.

The trade-off is that a rotation within 5 seconds after a previous refresh waits at most 5 seconds
before tokens signed with the new key validate. A refresh fetch that this request itself triggers and
that fails (a connection error or timeout) is not a verdict on the token either: that request gets
the same 503. After a failed fetch, callers fail fast with its error for up to 5 seconds (capped by
`OIDC_HTTP_TIMEOUT_SECONDS`) rather than each starting another fetch against an IdP that is down. All
waiting is bounded by `2 * OIDC_HTTP_TIMEOUT_SECONDS + 5` seconds in total, after which the request
is denied. `AuthMiddleware` is the only place a bearer token is validated, through
`validate_token_async`; the FastAPI dependencies validate nothing and are identity-only (they read what
the middleware established, or the session). The database lookups in the bearer path
(`_bearer_identity`, `_get_user_auth_facts`, provisioning, the Kubernetes service-account lookup) run
in a bounded pool of up to 8 threads (`mlflow-oidc-auth-db`; 5 with the default database pool, see `docs/configuration.md`), in a copy of the request's context, off
the event loop. Which pool does what, and what bounds its queue (`0`, the default, is unbounded for each):

| Pool | Threads | Work | Queue bound |
|---|---|---|---|
| `mlflow-oidc-basic-lookup` | 2 | the one cheap query behind a basic-auth credential (30-second deadline: 503) | `BASIC_AUTH_MAX_QUEUED` |
| basic-auth verifier | 1 | the password hash of a credential whose account and prefix matched (30-second deadline: 503) | `BASIC_AUTH_MAX_QUEUED` |
| `mlflow-oidc-auth-db` | up to 8 | bearer and facts lookups: identity binding read, the user's auth facts, service-account checks; the lock-free already-bound steady state | `AUTH_DB_MAX_QUEUED` |
| `mlflow-oidc-auth-provision` | 2 | first-use provisioning, first-use adoption of an unbound account, the first binding of an external service account | `AUTH_PROVISION_MAX_QUEUED` |

All authentication pools run daemon threads and are stopped, without waiting for a call in progress, when the application shuts down (the lifespan end and `atexit`): a worker stuck in a database or identity-provider call never keeps the process from exiting.

The provisioning pool is the only one that takes the per-username stripe lock (one lock family serializes provisioning and
its identity link, adoption and external-service-account binding for a username), because a group-detection
plugin can hold it for a long time; a request waits at most 30 seconds for it and then gets the retryable 503, and the worker itself stops waiting for the lock after the same 30 seconds (a queued task whose caller has gone is dropped before it starts). The lookups on `mlflow-oidc-auth-db` have the same 30-second deadline. The group-detection plugin (`OIDC_GROUP_DETECTION_PLUGIN`) never runs on a pool worker or under that lock: each call has its own daemon thread (one call is shared by the concurrent first requests of one account, and none is made when the account exists or policy would decline the token regardless of groups: an under-scoped token, a provider that does not provision just in time), the request waits for it at most 30 seconds and is then answered with the retryable 503 (nothing remembered), and at most 8 such calls may be alive at once; past that a request waits for a free slot within the same 30-second deadline and is refused with the same 503 only if none frees up, and the abandonment is logged at ERROR once a minute. Interactive OIDC login runs the same plugin the same way and shares those 8 slots: a login whose plugin fails, hangs or finds no slot is refused. The workspace-detection plugin (`OIDC_WORKSPACE_DETECTION_PLUGIN`), which gates nothing, runs only for an admitted login, on its own daemon thread with the same deadline and its own budget of 8 live calls; with that budget full it is skipped at once and the login goes on without its workspaces. A login can therefore wait up to about 60 seconds when both plugins hang. Policy declining to provision an account is remembered for 30 seconds, like a refusal. A hung
plugin therefore never parks the lock-free lookup threads. They never write the request's context variables (`_BEARER_IDENTITY`,
`_WORKLOAD_BEARER`): those are set on the loop from what the lookups return. Overflow of the pool's
queue is unbounded by default; the opt-in `AUTH_DB_MAX_QUEUED` makes its overflow the same retryable 503. First-use provisioning, adoption and external binding run on a separate 2-thread pool, with an unbounded queue by default (opt-in bound `AUTH_PROVISION_MAX_QUEUED`). An account that policy refused, or that another identity owns, is remembered for 30 seconds; a provisioning that did not finish (a plugin raised, a write failed) is refused for that request only and remembered by nothing. These lookups add no statement to the budget above.

A failed access-token credential is made to cost the same time whichever way it fails, but only while
the timing difference exists. Carried-over legacy secrets (the rows the token migration left behind,
which have no `token_prefix`; they are found by that, not by how their hash looks) keep whatever
hash they were written with, and it can be far slower than the pbkdf2 of current tokens, so an
unknown account or a wrong secret on a cheap row returns measurably sooner than one on a legacy row.
A junk credential (no such account, no such prefix, an empty secret) is never hashed: it costs one cheap
query on a small lookup pool (the session closed at once) and a `asyncio.sleep` of the measured cost of one
current-format verification, which holds no thread and no connection. While any legacy row remains, a failed response is also padded,
in the async layer, with `asyncio.sleep` up to the measured cost of the slowest legacy hash actually
present (one sample per distinct hash method, so a `pbkdf2:sha256:600000` row is measured as that and
not as a fixed scrypt). The padding is counted from when the verification began on its thread, so
time spent queued never eats into it.

Whether legacy rows exist, and their cost, are found by a scan at start-up and then every hour on a
background thread, whatever the answer was (a restored or imported table can bring one back). Nothing on the request path scans or measures: a failed
credential adds no statement for it, and an empty secret opens no session at all. While no legacy row
exists nothing is padded. Before the first scan has succeeded (it runs on the background thread,
started by `init_db`, which returns without scanning or measuring, and is retried every 30 seconds
after a failure) failures **are** padded, with the cost of werkzeug's default hash method: failing
safe costs a timer, not a gap in the equalisation.

A scan that keeps failing on a persistent database keeps the conservative padding (fail-safe, never off) and logs a WARNING once per 10-minute
window naming only the exception class. With an in-memory SQLite database there is no thread: `init_db` runs one scan inline on the thread that
can see the database, so the padding reflects what is there (none, for a fresh in-memory database).

The padding costs no CPU per junk request (a timer, not a hash) and holds no thread, so it cannot
be switched off by keeping workers busy and a valid verification never queues behind it. Run the
token migration (re-issue or delete the carried-over secrets) to remove the timing difference
altogether.

One residual remains: under verifier load, a prefix-less password for a username that holds a legacy
secret waits on the verifier queue (it is hashed there), while one for a username without it does
not, so latency can reveal that a legacy secret exists. Migrating to tokens removes it.

A basic-auth request that waited more than 1 second between its lookup and its verification issues
one extra read-only `SELECT ... WHERE id = :id AND token_hash = :hash` (the revocation re-check, no UPDATE),
and is refused if no row is found. This is a deliberate exception to the statement budget, approved by the maintainer on 2026-12-06 in the review of #529:
a 4th statement only on basic-auth requests that queued for more than a second. The budget above is measured
on unqueued requests, which the perf gate covers; they issue no such statement. When `last_used_at` is stale
the write that records the use matches the token's id and hash instead, so a token revoked or replaced before
that write is refused.

The verification queue is unbounded by default. `BASIC_AUTH_MAX_QUEUED` (default `0`) is an opt-in bound; past it a request gets the retryable 503,
never a 401. There is no per-client limit. The cost of a flood: junk credentials cost one cheap query plus
a sleep that holds no thread; a guessed username with a matching prefix costs one hash on the single
verification thread, bounded by `BASIC_AUTH_MAX_QUEUED` if set.

While a prefix-less legacy secret exists for a username, **any** prefix-less password presented for that username costs one legacy
hash on the verification thread, whether or not it is the right one. A flood naming such an account can therefore occupy the verifier with
the slowest hashes. Set `BASIC_AUTH_MAX_QUEUED` (for example `512`) so a flood gets the retryable 503 instead of an unbounded queue, and
migrate those users to access tokens (re-issue or delete the carried-over secrets), which removes the cost.

The limit: the padding brings every failure up to the slowest legacy hash, so a row cheaper than that
but dearer than the cheap dummy is still equalised only up to the padding.

A rejected basic-auth credential adds no statements: the reason (`TokenCheck`) comes from the
lookup that already runs, and is only logged and audited (`auth.denied_bad_credentials`).

## Baseline

Measured 2026-08-09 on `d1d44ef`, Apple M-series / macOS, Python 3.14, SQLAlchemy 2.0.46,
MLflow 3.14.0, PostgreSQL 18.3 (local), 200 iterations per scenario.

### Statements per request — the budget

Identical in all 72 cells (2 databases x {1, 50, 500} users x {0, 20, 200} groups per user):

| Scenario | Statements per request | Where they go |
|---|---:|---|
| `unprotected` | **0** | `_is_unprotected_route` returns before any store access |
| `session` | **2** | `_get_user_auth_facts` -> `get_profile`: one `load_only` select on `users`, one `selectinload` on `groups` |
| `bearer` | **2** | same; token validation itself touches no database |
| `basic` | **3** | one select in `UserTokenRepository.authenticate` to load the matching token row (by prefix, or by being the user's one prefix-less carried-over token), then the 2 above |

Denial paths, asserted in `test_auth_path_baseline.py`:

| Denied request | Statements |
|---|---:|
| No credentials | **0** |
| Invalid/forged bearer token | **0** |
| Basic auth, wrong password | **1** |
| Basic auth, unknown user | **1** |

### Wall time

Median / p95 milliseconds per request at the ASGI boundary. Both databases are local, so
these understate a production round trip; they are recorded for orientation, not as a contract.

> The `basic` column is the **T0** measurement, taken before #336 changed how token secrets are
> hashed. It now costs ~2.8 ms rather than ~50 ms for any secret written after that change; see
> the findings below. The other three columns are unaffected.

| db | users | groups/user | unprotected | session | bearer | basic |
|---|---:|---:|---|---|---|---|
| sqlite | 1 | 0 | 0.41 / 0.48 | 1.09 / 1.28 | 1.28 / 1.74 | 48.91 / 51.23 |
| sqlite | 1 | 20 | 0.45 / 0.57 | 1.32 / 1.82 | 1.43 / 1.83 | 51.10 / 53.18 |
| sqlite | 1 | 200 | 0.49 / 0.59 | 2.41 / 2.85 | 2.63 / 2.95 | 52.59 / 54.52 |
| sqlite | 50 | 0 | 0.50 / 0.65 | 1.51 / 1.84 | 1.64 / 1.86 | 52.14 / 54.07 |
| sqlite | 50 | 20 | 0.49 / 0.58 | 1.56 / 1.81 | 1.64 / 1.89 | 51.19 / 54.30 |
| sqlite | 50 | 200 | 0.43 / 0.58 | 2.03 / 2.42 | 2.15 / 3.07 | 51.65 / 53.76 |
| sqlite | 500 | 0 | 0.40 / 0.43 | 1.30 / 1.74 | 1.16 / 1.36 | 50.32 / 52.59 |
| sqlite | 500 | 20 | 0.44 / 0.52 | 1.27 / 1.89 | 1.34 / 1.67 | 50.85 / 55.93 |
| sqlite | 500 | 200 | 0.48 / 0.65 | 1.95 / 2.61 | 2.08 / 2.78 | 51.75 / 56.25 |
| postgres | 1 | 0 | 0.43 / 0.47 | 1.48 / 2.05 | 1.57 / 2.22 | 53.44 / 55.41 |
| postgres | 1 | 20 | 0.52 / 0.64 | 1.90 / 2.46 | 2.36 / 2.88 | 53.99 / 56.69 |
| postgres | 1 | 200 | 0.57 / 0.71 | 3.14 / 4.21 | 3.43 / 4.57 | 55.15 / 67.37 |
| postgres | 50 | 0 | 0.51 / 0.62 | 2.23 / 3.63 | 2.44 / 2.89 | 52.37 / 55.48 |
| postgres | 50 | 20 | 0.42 / 0.50 | 1.57 / 1.87 | 1.74 / 1.95 | 51.88 / 53.74 |
| postgres | 50 | 200 | 0.43 / 0.54 | 2.38 / 2.98 | 2.58 / 4.03 | 52.34 / 54.31 |
| postgres | 500 | 0 | 0.42 / 0.50 | 1.39 / 1.55 | 1.47 / 1.67 | 51.10 / 53.13 |
| postgres | 500 | 20 | 0.42 / 0.49 | 1.51 / 1.88 | 1.73 / 2.98 | 51.49 / 54.13 |
| postgres | 500 | 200 | 0.44 / 0.54 | 2.75 / 4.28 | 2.93 / 3.89 | 54.89 / 57.68 |

## Findings

**The 2-query claim is confirmed, with one correction to its scope.**

Issue #305 stated that the admin-status check (since folded into `_get_user_auth_facts`) "runs on every authenticated request and issues
2 uncached queries via `get_profile`". Measured:

- **2 queries: confirmed.** `UserRepository.get_profile` emits exactly two statements — a
  `load_only` select on `users` and a `selectinload` on `groups`. This holds on SQLite and
  PostgreSQL alike, and at every point in the matrix.
- **Uncached: confirmed.** Two consecutive `get_user_profile` calls cost four statements. Nothing
  on this path consults `PERMISSION_CACHE_TTL_SECONDS` or the `mlflow_oidc_auth/cache/` backend,
  both of which exist and are used elsewhere.
- **"On every request": too strong.** Requests on an unprotected prefix — `/health`, `/login`,
  `/callback`, `/oidc/static`, `/oidc/ui`, `/metrics`, `/docs`, `/redoc`, `/openapi.json` and
  `/static-files` — return from `dispatch` before any store access, at **0 queries**. Since
  `/static-files` serves MLflow's entire React bundle, a real browser session issues many more
  0-query requests than 2-query ones. The claim is correct for every *authenticated* request;
  it is not correct for every request.
- **Basic auth costs 3, not 2.** `UserTokenRepository.authenticate` adds a select, indexed on the
  token's prefix, to load the matching token row before the admin check runs. Any downstream work
  that assumes a flat 2 has to account for this path. The first use of a token in any given minute
  adds one more statement, an `UPDATE` of `last_used_at`; steady state within that minute stays at 3.

**The count is constant in both dimensions of the matrix.** Statement count does not move with
the number of users (1 -> 500) or with group membership (0 -> 200 groups per user).
`selectinload` batches the group load into one statement rather than degrading to one per group,
so the 2 does not become 2 + G. `test_admin_check_is_constant_in_group_count` guards that.

**Wall time is flat in user count and mildly sensitive to group count.** Going from 0 to 200
groups per user adds roughly 1 ms to a session request (~1.3 ms -> ~2.4 ms on SQLite,
~1.5 ms -> ~3.1 ms on PostgreSQL) at an unchanged 2 statements — that is row and entity
materialization inside the second query, not extra round trips. Growing from 1 to 500 users
changes nothing measurable, as the unique index on `users.username` predicts.

**Basic auth was ~25x more expensive than session or bearer, and it was not the database.** At
T0 a basic-auth request cost ~50 ms against both databases, of which a directly measured
**48.2 ms was `check_password_hash`** — Werkzeug's `scrypt:32768:8:1`. The 3 SQL statements were
noise beside it.

This was fixed in #336, after the baseline was taken. Nothing in this plugin stores a
human-chosen password: at the time, every value in `users.password_hash` came from
`generate_token()` (24 characters, 62-character alphabet, ~143 bits of entropy), and no endpoint
accepted an operator-supplied one; the same is true today of every value in `user_tokens.token_hash`
(issue #189 moved tokens into their own table, one row per named token, in place of the single
`users.password_hash`). A memory-hard KDF exists to make brute-forcing *low-entropy* passwords
expensive, so against 143 bits it bought nothing. Hashes use
`pbkdf2:sha256:1000` (`TOKEN_HASH_METHOD` in `repository/user_token.py`), taking a basic-auth
request from **50.98 ms to 2.81 ms median** — into the same range as session and bearer — at an
unchanged 3 statements.

Hashes written before that change keep verifying under their original method and are never
re-hashed in place, so a deployment that upgrades and rotates nothing still pays the old ~50 ms
until its tokens are rotated. Measure that path with `--hash-method scrypt:32768:8:1`.

## Artifact downloads

With `--serve-artifacts`, every artifact byte passes through the server, and so through the
plugin's ASGI→WSGI bridge (`AuthAwareWSGIMiddleware`). Issue #152 reported model downloads
about 10× slower with the plugin than without it.

### Running the benchmark

```bash
# Any S3-compatible endpoint; RustFS is the quickest locally
docker run -d --name rustfs -p 9000:9000 -e RUSTFS_ACCESS_KEY=rustfsadmin \
    -e RUSTFS_SECRET_KEY=rustfsadmin rustfs/rustfs:latest

python scripts/bench_artifact_download.py --s3-endpoint http://127.0.0.1:9000

# The streaming contract, as a test
pytest mlflow_oidc_auth/tests/perf/test_artifact_streaming.py
```

The script starts plain MLflow and MLflow with the plugin side by side, one worker each, against
the same bucket. It then downloads through both, as a non-admin user who holds `READ` on the
experiment, so every request takes the full permission check. `--size-mb`, `--small-files`,
`--iterations`, `--concurrency` and `--json` adjust a run. The large artifact is written to disk
three times — the payload, the server's upload spool and its download temp file — so keep
`--size-mb` well below the free disk.

### Baseline

Measured on 2026-09-28 on one machine (Apple silicon, RustFS on loopback), MLflow 3.16.1, with
the defaults: 100 MiB artifact, 100 × 64 KiB files, median of 3.

| scenario | plain MLflow | with plugin | ratio |
|---|---|---|---|
| GET 100 MiB | 0.10 s (1049 MiB/s) | 0.10 s (1034 MiB/s) | 1.01× |
| client, 100 MiB | 0.12 s (830 MiB/s) | 0.13 s (756 MiB/s) | 1.10× |
| client, 100 × 64 KiB | 0.32 s | 0.66 s | 2.07× |
| 4 parallel GETs | 0.34 s (1169 MiB/s) | 0.34 s (1189 MiB/s) | 0.98× |

### Findings

**Large downloads are at parity; #152 was an MLflow bug.** On the reported versions — plugin
5.6.1 with MLflow 3.4.0 — a 100 MB download ran at 2.5 MB/s. Plain MLflow 3.4.0 under uvicorn
ran at the same 2.6 MB/s, while under gunicorn it reached 40 MB/s. MLflow before 3.8 served
proxied downloads with `yield from file_handle`, which iterates a binary file *line by line*.
For binary data that means ~255-byte chunks, ~410,000 of them per 100 MB. Each chunk costs a
thread-to-event-loop hop in any ASGI→WSGI bridge (~100 µs under uvicorn), against a few µs as a
socket write under gunicorn. The plugin always runs on uvicorn, so it exposed the bug that a
gunicorn no-auth deployment never hit.

MLflow fixed it in mlflow/mlflow#19520, released in 3.8.0, which streams in 1 MB chunks.
Every plugin release since v6.0.0 requires a fixed MLflow.

`test_artifact_streaming.py` pins the contract by chunk count rather than by time. A 4 MiB
artifact must reach the client in at most 514 body messages, none larger than 1 MiB. Line
iteration produces 16,384. The limits catch MLflow going back to small chunks, and they catch
the bridge re-chunking or buffering the whole body in memory.

**Small files pay the per-request cost.** Each download is one authenticated request: the
middleware stack, then the Flask-side permission check. On one saturated worker that adds about
3 ms per request, so 100 small files take roughly twice as long. With several workers, and the
MLflow client's parallel downloads, it is mostly hidden. This cost is governed by the
per-request budget above and by `test_query_counts.py`; nothing about it is specific to artifacts.

**Concurrency is not serialized.** The bridge runs each request in its own
`ThreadSensitiveContext`, so parallel downloads proceed in parallel.

**A stalled download does not hold a thread (issue #551).** Flask requests share `WSGI_THREADS`
threads per worker (default 4). A download used to keep one until its client had read the last byte,
so four clients that stopped reading a 100 MiB artifact made an `experiments/get` call time out after
15 s. The bridge now gives the thread back after the first chunk and reads each further one on a
separate pool; with 16 stalled downloads the same call took 0.01 s (2026-12-22, MLflow 3.19.0 and
3.16.0, an S3 emulator on loopback). Download speed is unchanged. `test_wsgi_streaming.py` pins it.

MLflow 3.19 can also serve downloads and uploads from FastAPI routes. The plugin does not use them:
uploads were several times slower than through the bridge, and downloads would skip MLflow's own
`Host` and CORS checks, which it applies to its Flask app.

### Deployment notes

- For very large models, consider `--no-serve-artifacts` together with bucket credentials or
  pre-signed access on the clients. Downloads then go straight to the object store and never touch
  the server. The trade-off is that artifact access is governed by the bucket's IAM, not by this
  plugin's per-experiment permissions.
- Proxied downloads are staged in the server's temp directory before streaming, so size the pod's
  ephemeral storage for the downloads you expect at once. A copy stays until its download ends; each
  worker keeps at most five times `WSGI_THREADS` of them (20 by default).
- Set `--workers` (`MLFLOW_WORKERS`) for the concurrency you expect. A single worker serializes
  the per-request cost described above.

## Caveats

- Wall times are from one machine with a local database. Treat the *statement counts* as the
  portable result and the timings as indicative.
- Statement counts transfer between dialects; query *plans* do not. Nothing here is a claim
  about the PostgreSQL planner.
- `OIDC_PROVISION_ON_BEARER_AUTH` is off, as it is by default. With it on, a bearer request adds
  a `has_user` check — one more statement on every bearer request, not just the first.
- The benchmark does not mount MLflow's Flask app, so it excludes the Flask `before_request`
  authorization hooks. Those are a separate budget, measured by `test_query_counts.py` (#253).
