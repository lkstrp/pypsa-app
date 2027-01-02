# PyPSA App

> [!WARNING]
> This project is in early development. Expect frequent breaking changes and bugs.

trigger

Self-hosted web application for analyzing and visualizing PyPSA networks. It runs
workflows such as PyPSA-Eur on local or cluster compute. A built-in assistant helps with
analysis and runs.

## Running the App

**Local mode** needs no Docker, see [Local mode](#local-mode).

**Self-host** runs the published image with Postgres, Redis, a worker and the exec host. It needs
an S3 bucket of your own, which holds the files of all projects. Edit `compose/.env` before the
first start:

- Set the secrets (`POSTGRES_PASSWORD`, `EXEC_HOST_SECRET`) and `REDIS_PASSWORD`, which ships empty
  and is required (`openssl rand -hex 32`).
- Set `PYPSA_APP_STORE_FILE_HOST_KEYS`, the signing keys of file links, which is required too:
  `[{"kid": "k1", "secret": "<at least 32 random characters>"}]`.
- Name the bucket with `PYPSA_APP_STORE_BUCKET_ENDPOINT`, `PYPSA_APP_STORE_BUCKET_NAME`,
  `PYPSA_APP_STORE_BUCKET_ACCESS_KEY_ID` and `PYPSA_APP_STORE_BUCKET_SECRET_ACCESS_KEY`. Without
  them the stack does not start.
- Set `PYPSA_APP_STORE_BUCKET_REGION` to your provider's region. The default is `garage`, so most
  providers need their own.

Then start it:

```bash
docker compose -f compose/compose.yaml up -d
```

Code execution ships off: [choose a runtime](docs/runs.md#choose-a-runtime) before you run
workflows. Pin a release with `PYPSA_APP_TAG`. The API listens on `127.0.0.1:8000` (`APP_BIND`, `APP_PORT`); Postgres and
Redis publish no ports, so reach the database with
`docker compose -f compose/compose.yaml exec postgres psql -U pypsa_app pypsa_app`.
Back up the database and the configuration, see [docs/backup.md](docs/backup.md).

### Behind a reverse proxy

Set `FORWARDED_ALLOW_IPS` to the address or network the app sees your proxy come from, for
example in `compose/.env`. The web server (uvicorn) reads it by itself and then takes each
visitor's address from `X-Forwarded-For`, which the proxy must set or append.

- Without it, all visitors count as one address and share the rate limits, because uvicorn
  trusts only `127.0.0.1` and `::1`.
- With the compose stack and a proxy on the host, the address is a Docker gateway address, not
  `127.0.0.1`. The access log of the api shows it while the setting is unset.
- Prefer the single address over a whole Docker network: the exec host, which runs users' code,
  shares a network with the api.
- Never use `*` or a network of length 0 such as `0.0.0.0/0`. Visitors could then make up their
  address, and the app logs a warning at the start.
- It must be in the process environment. The file named by `--env-file` does not supply it.
- Behind a Cloudflare tunnel, set `PYPSA_APP_INFRA_TRUST_CLOUDFLARE_IP=true` instead.

### Compute backends

`PYPSA_APP_RUNS_BACKENDS_FILE` points at a YAML file declaring the extra clusters a deployment can run workflows
on, alongside the built-in `local` entry that exists while code execution is on. See [docs/backends.md](docs/backends.md)
for the field reference and a compose example.

### Local mode

Single-user, no Docker: one process on SQLite, open only to the user who started it. It runs on
macOS and Linux (on Windows use WSL). From a source checkout, build the frontend once first with
`cd frontend/app && npm install && npm run build` (installs from a wheel ship it prebuilt).

```bash
pypsa-app                 # open the current folder (from a source checkout: uv run pypsa-app)
pypsa-app ~/my-study      # open this folder
pypsa-app ~/base.nc       # open a network file (.nc) in a new project
pypsa-app --yes           # open a folder without git without being asked
pypsa-app --no-browser --port 8080
pypsa-app --info          # version, interpreter, and the data/database env vars
```

**Which folder opens.** A folder that is already a project, or a git checkout, opens directly. Any
other folder is opened only after you confirm on the command line (the default is no). Without a
terminal to ask on, `pypsa-app` prints the command with `--yes` instead. Viewing networks and chat
work without git, while runs, diffs and undo need a git repository with a commit. Started in `/`,
your home folder or another [folder that cannot be a project](docs/workdirs.md#which-folders-open),
the app shows the project list; naming such a folder as the argument is an error. It also shows the
list when you answer no.

**The link.** The app prints a link with a token, and opens the browser unless `--no-browser` is
passed. Every API request needs that token, so open the app through the link. Treat the printed link
like a password: it works until the app stops. Each start makes a new token, so after a restart use
the new link. A browser that cannot read the data folder, such as one installed as a snap, shows an
error instead of the app: open the printed link then. Scripts send the token as a [bearer header](docs/runs.md#creating-runs-via-api). The API
docs are at `/docs`.

**Second start.** One app runs per data folder. `pypsa-app` or `pypsa-app <folder>` in another
terminal opens that folder in the running app, prints its link and exits. `--host`, `--port` and
`--reload` have no effect then. With another app version it stops and asks you to stop the running
one first.

**Over ssh.** Forward the app port and the file host port, which is the app port plus one, under the
same numbers, then open the printed link on your computer:

```bash
ssh -L 8000:127.0.0.1:8000 -L 8001:127.0.0.1:8001 user@host
pypsa-app --no-browser    # on the remote host
```

A registered directory is used in place, never copied (a run on a remote backend writes its
results back into it, never overwriting a newer local file); a registered network file is copied into
its new project and left untouched. Local mode reads env vars (`--data-dir` overrides
`PYPSA_APP_APP_DATA_DIR`). No env file is read, not even a `.env` in the working directory, unless
`--env-file` or `PYPSA_APP_ENV_FILE` names one. The Mode column of
[docs/configuration.md](docs/configuration.md) lists which settings apply, and a server-only one is
refused. The data directory and database are private to your user (0700 and 0600).

Contributors working on the assistant or project context run `make local` instead: the same local
mode with reload and the vite dev server, no Docker. See
[CONTRIBUTING.md](CONTRIBUTING.md#developer-loop).

## Documentation

- [docs/assistant.md](docs/assistant.md): what the assistant does, model choice, tracing and configuration.
- [docs/authorization.md](docs/authorization.md): project roles and the access policy.
- [docs/backends.md](docs/backends.md): compute backends and `PYPSA_APP_RUNS_BACKENDS_FILE`.
- [docs/backup.md](docs/backup.md): what to back up on a server and how to restore it.
- [docs/budgets.md](docs/budgets.md): budgets, the sign-up credit, monthly credit, "No limit" and what happens at zero.
- [docs/charts.md](docs/charts.md): the chart forms, the pill actions and what the assistant can adjust.
- [docs/configuration.md](docs/configuration.md): generated settings reference.
- [docs/glossary.md](docs/glossary.md): the store, bucket, site tier, snapshot, proposal and related terms.
- [docs/maps.md](docs/maps.md): the network map, stored map documents with their layers pane, and the basemap.
- [docs/runs.md](docs/runs.md): runtimes, the KVM overlay, the pixi store, capacity, creating runs via the API.
- [docs/threat-model.md](docs/threat-model.md): the sandbox boundary and the `unsafe-process` fallback.
- [docs/workdirs.md](docs/workdirs.md): project directories and their git state.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, the everyday commands and the contributor docs.

## License

The PyPSA App is licensed under the `AGPL-3.0` license.
