# Contributing

Thanks for helping with the PyPSA App. Run `make sync` to install the Python
environment with the extras the tests need, and `make deps` to fetch the pinned
downloads the tests and the stack need. `make dev` starts the whole stack with
live reload for the backend and the frontend, so you can edit and look at the
result right away.

Before you push, run `make check`. It runs lint, type checks, the backend and
frontend unit suites and the compose check, while CI adds the integration, e2e
and KVM suites described in [docs/dev/testing.md](docs/dev/testing.md). Install the git hooks once with
`prek install`, and run `prek run --all-files` to apply them to the
whole tree. Commit subjects follow Conventional Commits, for example
`fix(runs): keep the workdir on cancel`.

The deeper docs for contributors live here:

- [docs/dev/testing.md](docs/dev/testing.md): real-backend, KVM, stack-suite and benchmark setup.
- [frontend/DESIGN.md](frontend/DESIGN.md): the frontend design language.
- [frontend/app/README.md](frontend/app/README.md): working on the frontend app.

## Developer loop

`make local` runs the app in local mode with reload on SQLite plus the vite dev
server, with no Docker. It opens <http://localhost:5173> through a one-use link, so ports 5173, 8000
and 8001 must be free. The project it opens is `.local-project/`, a folder without git: set
`LOCAL_PROJECT_DIR=<checkout>` to try runs, diffs and undo. If the `pypsa-app`
process is killed with SIGKILL, its reload child keeps port 8000, so stop it before the next start.
State lives in the gitignored `.local-data/` (`LOCAL_DATA_DIR=<dir> make local` picks another
one); delete it to start from an empty database. Settings whose Mode column in
[docs/configuration.md](docs/configuration.md) reads `both` or `local` come
from the environment or an env file. No file is read unless `--env-file` or
`PYPSA_APP_ENV_FILE` names one; `make local` passes the root `.env` when it
exists. `make dev` is the compose stack for server-mode work and takes its
variables from `compose/.env` and `compose/dev.env`.

`workflows/pypsa-eur` is a gitignored fork checkout that `make deps` fetches.
`pins.toml` only points at the model's `model.yaml`, whose `workflow.repository`
and `pinned_ref` are the sole pin. Change the fork in a PR on the fork, then
open one PR here that bumps `pinned_ref`. `make deps` refuses a tree with local
changes.

Docs for people who run the app are indexed in the [README](README.md).
