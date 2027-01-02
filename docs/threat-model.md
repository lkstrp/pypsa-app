# Threat model

What the assistant's execution path defends against and where the line is drawn. The
enforcement mechanics of project roles are in [authorization.md](authorization.md); this
document covers the agent side.

## Boundary

The microVM is the security boundary. Model-generated code (exec tool calls,
notebook cells) runs inside it under the `microvm` runtime, with
only the mounts the mount table grants. Anything the model can make a process do
is assumed to be hostile to the host, and the VM is what contains it.

Mounts keep microsandbox's default `STRICT` stat virtualization, so a symlink the guest
makes never becomes a host symlink. It lands as a regular file holding its target, marked
by the `user.msb.override_stat` xattr. Host readers decode these pseudo-symlinks
(`guest_stat`) under the same containment as real links: hub file reads in
`workdir.tree`, and the snapshot walk, which keeps only links into the tier.

The VMs live in the `exec-host` service, a credential-free process:
it holds no `PYPSA_APP_INFRA_DATABASE_URL`, `PYPSA_APP_INFRA_REDIS_URL` or backends file, and it alone
carries `/dev/kvm`. The api and worker reach it over HTTP with a bearer
`EXEC_HOST_SECRET`, and it confines every cwd to its projects root and enforces the mount policy.
A call's record paths, `.git` and `.snakemake` must resolve inside its workdir: the route
confines the record paths, and the mount table checks all three on the finished bind.

The exec host's network holds only the api and worker besides it. Postgres and Redis sit on
an internal `data` network that only the api and worker join, so code that escapes a VM onto the exec
host reaches neither. Redis holds the rate limits, live streams and caches and requires a
password (`REDIS_PASSWORD`), which the exec host is not given. `make check-compose` enforces the credentials, both networks and
the password on the compose stacks.

Sign-ins are rows in PostgreSQL. A row holds the SHA-256 hash of the cookie's secret, never the
secret, so a copy of the database holds no usable sign-in. Restarting Redis or clearing the cache
signs nobody out.

`unsafe-process` is the documented fallback: tool calls run as plain subprocesses
with no boundary: users and the assistant can read and change every project's files.
It is for single-user local mode and trusted deployments, and it is never a defense
against model-generated code. The self-host stack ships with execution `disabled`, so
running unconfined is the operator's [choice](runs.md#choose-a-runtime). The exec host still enforces
the mount policy there by path: while a run is live in a workdir, every call is refused
(`workdir_readonly`). A subprocess, in local mode and on the exec host, gets its parent's
environment minus every `PYPSA_APP_` and `EXEC_HOST_` name and any name ending `_KEY`, `_SECRET`,
`_TOKEN` or `_PASSWORD`, so the LLM key, the database URL and the exec host's secret are not handed
to a run or a tool call ([command environment](runs.md#command-environment)). The filter is no
boundary: without a microVM a process can still read its parent's environment. Each turn also has a call
budget, a per-call and per-turn time limit and an output cap, which bound a runaway
script but are not a boundary.

## Local mode

Local mode is single-user: whoever is let in acts as the built-in administrator. Other accounts on
the computer and pages in the user's browser can reach the port, so every request under `/api/` needs
the token of the current start, either as the cookie the browser gets or as
`Authorization: Bearer <token>`. `/health`, `/docs` and the app's static files answer without it.
Signed file links are served by the file host, which checks their signature instead.

Each start makes a new token and writes it to `token` in the data folder, readable only by the user,
and removes it when the app stops. The link printed in the terminal carries the token. Opening it
swaps the token for an `HttpOnly`, `SameSite=Strict` cookie named after the port and redirects to
the address without it. The access log does not show it.

The browser the app opens gets the path of a page in the data folder, which only the user can read
and which leads to the app. A link handed to the browser would be on a command line, which other
accounts can read, and one of them could open it first. The page holds a one-use link code instead of
the token. The code works once, for five minutes, and a new start voids it.

The token does not protect against:

- processes of the same account, which can read the token file and the database. That includes the
  assistant's tool calls under `unsafe-process`;
- root;
- anyone who can read the traffic of a `--unsafe-network` bind, which is not encrypted;
- a server another account runs on another port of `localhost` or `127.0.0.1`. Browsers ignore ports
  for cookies, so such a server receives the cookie when the user visits it. The cookie holds the
  token, so the server can use it itself. Its pages can no longer change anything from the browser
  (see Cross-site requests);
- anyone who sees the printed link, for example in a terminal log, until the app stops.

The app listens on its port before it prints or opens a link, so what answers there is this start.
One exception needs `--unsafe-network`: on macOS another program can listen on `127.0.0.1` beside a
wildcard bind and then receives the requests of the printed `127.0.0.1` link. With `--host ::` the
link names `localhost`, which may reach a program listening on IPv4.

The app also answers only requests whose Host header names `localhost`, `127.0.0.1`, `[::1]` or
the explicit `--host` the CLI bound to, unless that is a wildcard. Any other Host gets a 400 before
routing or identity resolution runs. This stops DNS rebinding: a page whose domain is re-pointed at
127.0.0.1 shares an origin with the API after the rebind, but its requests still carry the page's own
hostname. A network client chooses its own Host header, so the check does not keep it out.
`pypsa-app` therefore refuses a non-loopback bind in local mode unless `--unsafe-network` is passed,
and then every client that has the link gets the administrator's access. Binding beyond loopback is
not a supported way to share an instance; sharing needs server mode.

Server mode has no Host check. Its session cookies are bound to the real origin, so
a rebound page carries no identity.

## Cross-site requests

A page on another site can make a signed-in browser send requests with its cookies, and a sibling
subdomain counts as another site. In both modes the app answers a `POST`, `PUT`, `PATCH` or `DELETE`
with 403, before any token check or rate limit, when the browser says it came from elsewhere:
`Sec-Fetch-Site` is neither `same-origin` nor `none`, or, without that header, `Origin` names another
host than the request's `Host`.

The exceptions are:

- the origin of `app.base_url` (local mode also its loopback addresses) and the origins named in
  `app.cors_origins`. `*` names none;
- a request with a bearer token and no cookie, as runs and scripts send it. The route still checks
  the token;
- a request with neither header, as scripts send it.

## API docs pages

Server mode serves no `/docs` or `/redoc`. Those pages load scripts from a CDN, which would run on
the origin of the session cookie. The schema stays at `/api/v1/openapi.json`. Local mode serves
both pages.

## Run token

When a bucket is configured, each run gets a bearer token minted at submit. It
authorises only store pointer writes and uploads on behalf of that run. The app
keeps the sha256 of the token, never the token, so a database read does not leak
usable credentials. The token stays valid while the run is live and for
`PYPSA_APP_RUNS_TOKEN_GRACE` seconds after it finishes, then resolves to nothing. Inside
the grace, a token of a delivered or nothing-to-deliver run can no longer commit
a snapshot version: proposals are taken only from live or pending runs. Run
tokens and sessions alike publish snapshots only as proposals; no other route
publishes one. A run's code can read its own token, so the scope is the limit:
it cannot read private data or act as a user, and the store reads need no
credential. The shared cache is not isolated between users: any run can write the first-writer-wins public
pointer for a cache key, and other users' runs then reuse it. Blob hashes are
verified on read, but the name-to-blob mapping is trusted, so a poisoned key
serves its blob to every later run that asks for that name.

## Bucket credentials and snapshots

Only the api and worker hold `STORE_BUCKET_*`, and the exec host never does (`make check-compose`
guards the split). A run VM and the model's code reach the bucket only through presigned URLs and
the run token routes. A snapshot is trusted data: a user with write access to a project publishes
files and a git bundle that the next workdir rebuild materialises on the hub, so project write
access already implies that content. Object names are content hashes the hub verifies on upload
(`x-amz-checksum-sha256`) and the materialiser re-checks, so a bucket cannot serve other bytes
under a name unnoticed. Anyone with bucket access can still read every project's content and delete
objects, which makes the bucket as sensitive as the database.

The bucket holds no list of file names, but the git bundle of a project carries the paths and the
history of its git-tracked files. After a project is deleted, its files stay in the bucket for 7 days
(`PYPSA_APP_STORE_GC_GRACE_SECONDS`), longer if the provider keeps deleted files. Outputs its runs
put into the shared cache stay until the cache cap (`PYPSA_APP_STORE_CACHE_CAP_BYTES`) drops them,
and no cap is set by default. The names, chats and everything else of the project stay as long as
the operator keeps [backups](backup.md), so a dump is as sensitive as the database.

## Metering

Metering reads only state the host writes. A guest can write the control dir, the exit file and
the workdir, so none of them is billing input. A microVM run's span (`vm_cpus`, `launched_at`,
`stopped_at`) lives on the run row. The worker stamps `vm_cpus` from the exec host's
authenticated `create` reply, `launched_at` from its own clock before it calls `create`, and
`stopped_at` the first time it sees the run exited, with the first write winning. Usage is
`vm_cpus` times the span from `launched_at` to `stopped_at`, capped at now. As a backstop, a usage
sample with a negative quantity or without a job name is rejected. A microVM run already active
when the span columns were added has no span, because adoption never launches, so it stays
unbilled for the rest of its life.

Each job of a run has one ledger entry that holds its use so far, and a unique key on the run and
the job keeps it at one. A higher total raises the entry at the price and time of its first look,
so two writers at once bill the run once. A lower total changes nothing and is logged.

Deleting a run does not escape the bill. A run delete first records the final sample of a run
whose `run`, `stop` or `meter` job is still open, and is refused with a 503 when it cannot, so the
open job meters the run later. A project delete records the same sample for every run before it
removes anything, and one failed sample refuses it. An admin force delete, and a run whose backend
is inactive or gone, lose that sample with a logged warning.

With budgets on, the balance is checked before each model call of an answer and of its helpers.
Nothing is reserved, so a wallet can be overrun by one call per open answer and one per helper
working at that moment. A call whose ledger row could not be written is logged and not counted.
Chat titles and summaries are not checked on their own and only run after an answer that ended
well.

## Availability

In server mode, project write access trusts content but not capacity. Every path whose work scales
with project data or caller input (editor uploads, records, run tokens, chart and map requests) is
linear or has a bound that is checked before it allocates. A request over a bound gets a 422, and a
body over its size limit a 413.
A viewer's own browser tab gets linear algorithms and a depth cap but no budget. Local mode is
single-user and accepted as is.

The api counts a body while it reads it and stops at the limit, before any route code runs. The
limit is 1 MiB, with four larger groups: the two file uploads take the configured
`PYPSA_APP_NETWORKS_MAX_UPLOAD_SIZE_MB` plus 1 MiB for the form around the file, feedback reports 16
MiB, document writes 4 MiB, and the store's pointer and snapshot writes 128 MiB. A body in a larger
group is read only once the caller is known to be an active user or, for the store, a run. The
project role is checked after the read. Multipart text must be UTF-8, and a request that names
another charset gets a 415, since some codecs are slow enough to block the process.

The exec host checks its secret before it reads a body, and reads at most 16 MiB.

## Project files

A project's files are user content, and some of it is HTML or SVG that runs script. The app
origin never serves it. The api authorizes a request, resolves the path to a blob or a workdir
file, and answers with a signed link to the file host: a second ASGI app on its own port in the
api process, on another registrable domain than the app (`PYPSA_APP_STORE_FILE_HOST_URL`). Every piece of content
gets its own subdomain, so one file cannot read another's storage, and none of it shares a cookie
or an origin with the app. A blob's subdomain comes from its digest. A workdir file's always comes
from its path, inode, size, mtime and ctime, with or without a known digest, since a cached digest
can be older than the bytes.

A link is `<kid>.<payload>.<HMAC-SHA256>` in the URL path, never the query, so a referrer or a log
line of the page it opens on does not carry it. It names the content, the display mode and an
expiry. The file host checks the expiry once, when a request starts, and holds no session: a link
is the whole grant, and a link a user shares works until it expires. The expiry is rounded up to
a half-lifetime window, which keeps a link stable for caching, so it lives between 1x and 1.5x its
TTL: up to about 450 s for `inline` and `text` and 5400 s for `download` and `zip` at the defaults
(`PYPSA_APP_STORE_FILE_LINK_INLINE_TTL`, `PYPSA_APP_STORE_FILE_LINK_DOWNLOAD_TTL`). Listing a new key in `PYPSA_APP_STORE_FILE_HOST_KEYS` first rotates
keys without revoking anything. Removing a key from every listener stops new requests on its links,
but a browser may reuse a response cached until the link expires, and nobody can recall delivered
bytes.

The file host decides what a response claims to be from the detected bytes, never from the
extension, the filename or the link: an `inline` link shows PNG, JPEG, GIF and WebP as images, and
an HTML page only when it is loaded in an iframe and is under 32 MiB, under a CSP that sandboxes
it without popups, forms or top-level navigation. A `text` link is `text/plain`, and everything
else, SVG included, is an octet-stream attachment. Every response carries
`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and CORS for the app origin
without credentials. A blob is checked against its known digest and answers `blob_corrupt` on a
mismatch found before the headers go out: a blob already in the local tier, one that fits in the
first peek, or any blob read through a Range request, which pulls and checks it whole first. A
larger blob only the bucket holds streams as it is pulled, with the final piece withheld until the
digest checks, so a mismatch cuts the response short of its `Content-Length` instead. No client
completes such a transfer, but one that acts on bytes as they arrive may have read an unverified
prefix. A blob whose size differs from the signed one is refused, as is a workdir file whose
inode, size or mtime changed since the link was made. A changed ctime refuses only the bytes
detected as an image or HTML, since those can render in the origin of the older content. Anything
else is served, as opening a network record hard-links its parquet files and so moves their ctime.
A workdir file with no known digest is otherwise served as is.

Minting does not read content. The listing and the redirect route only `stat`, and a path that leaves the workdir or names a dot segment is refused before any lookup.

The redirect `GET /projects/{id}/files/{path}?at=&as=` is the single app-side address of a
project file. It answers 307 to the signed link. When the file resolves to a stored version
(content-addressed), the redirect is `private` and cacheable until the end of the current
half-TTL window. A removed member gets no new link once the current window ends, and a link
already minted stays valid until its expiry, at most 1.5x the TTL after minting. A current
workdir file's redirect stays `private, no-store`, because its link pins the file's stat and a
rewritten file would 404 through a cached redirect. Errors are `private, no-store`.

Rule: the api never streams stored user bytes. An endpoint that returns a stored file answers 307
to the file host through the project file route. The live run log routes are the exception: the
text and JSON forms of a run's log (`text/plain`, never rendered) stay on the api and carry
`nosniff`. `networks/export` (an attachment) also stays until #1332. So does
`history/bundle`, an attachment with `nosniff` that is built per request and never stored.

The worker reads networks with PyPSA's netCDF importer only, because the HDF5 reader can run code
stored in the file. `.h5` and `.xlsx` networks are not converted.

Each conversion runs in a process of its own. The process gets a named list of environment
variables, no password and no open connection. It still runs as the app's user without a sandbox.
So it can reach the files of every project, the network and, on Linux, the environment of its
parent through `/proc`. The list of variables is therefore no boundary against a file crafted to
take over the parser. The app's own processes, which hold the passwords, still parse such files
too: the check whether a file is a network opens its header before the conversion, and charts
read NetCDF files of a project directly.

CSV files in a project are data and download byte for byte, with no guard against spreadsheet
formulas: whoever can choose a name in a project can also upload a CSV. The formula guard sits at
the app's own chart export.

Fetch through the redirect is unverified, because the build host's headless Chromium would not
launch. Per the Fetch spec it is expected to succeed, without credentials. The first hop is the
app's own origin, so the request origin is not tainted and carries `Origin: <app origin>`, which
the file host's CORS header allows (it sets no `Access-Control-Allow-Credentials`). No previewer
depends on it yet.

## Outbound credentials

Rule: the app sends each configured credential only to the endpoint it was configured for, and derives no
credential from another. The OTLP collector's bearer in `OTEL_EXPORTER_OTLP_HEADERS` goes to the collector,
never to the feedback sink. The sink gets `PYPSA_APP_INFRA_FEEDBACK_SINK_TOKEN` as its bearer, and a sink
without its own token gets no bearer.

## Server egress for chart maps

The api process fetches vector tiles from `osm_tiles_url` (OpenFreeMap by default) to draw the context
under a chart map. A request names only a tile's zoom and coordinates, so the tile server learns which
areas the maps show, nothing else. Tiles are kept on disk and fetched once, and
`osm_tiles_cache_cap_bytes` bounds that cache (2 GiB by default): above it the oldest tiles are deleted
and fetched again when a map needs them, so requests for many different areas cannot fill the disk. A
deployment without egress sets the URL to `none`. The fetch follows no redirects, and a tile over a size cap or one that does not
decode leaves the map bare instead of being cached.

## Server egress for the Katalog

The api and worker processes fetch the Katalog's `index.json` from `katalog.url` when it is set, and an
attach downloads the chosen run's files from `objects/` there. The default is empty, which makes no
request. A request carries no credential, cookie or netrc entry, so the Katalog's host learns the
server's address, the time and which files were attached. The fetches follow no redirects. An index over
a size cap or one that does not validate in full never replaces the last good copy, and a file is used
only when its size and hash match the index.
