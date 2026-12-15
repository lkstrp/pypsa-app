# Contributing

Thanks for helping with the PyPSA App. Run `uv sync` to install the Python
environment and `make deps` to fetch the pinned downloads the tests and the
stack need. `make dev` starts the whole stack with live reload for the backend
and the frontend, so you can edit and look at the result right away.

Before you push, run `make check`. It runs lint, type checks, the backend and
frontend unit suites and the compose check, while CI adds the integration, e2e
and KVM suites described in [docs/dev/testing.md](docs/dev/testing.md). Install the git hooks once with
`pre-commit install`, and run `pre-commit run --all-files` to apply them to the
whole tree. Commit subjects follow Conventional Commits, for example
`fix(runs): keep the workdir on cancel`.

The deeper docs for contributors live here:

- [docs/dev/development.md](docs/dev/development.md): the developer loop and how the code is laid out.
- [docs/dev/testing.md](docs/dev/testing.md): the test tiers and how to run them.
- [docs/dev/runs.md](docs/dev/runs.md): how runs execute, for people changing that code.
- [docs/dev/charts.md](docs/dev/charts.md): how the chart system is built.
- [docs/dev/agent.md](docs/dev/agent.md): how the assistant agent is built.
- [docs/dev/contextgraph.md](docs/dev/contextgraph.md): the context graph language and its boot checks.
- [frontend/DESIGN.md](frontend/DESIGN.md): the frontend design language.
- [frontend/app/README.md](frontend/app/README.md): working on the frontend app.

Docs for people who run the app are indexed in the [README](README.md).
