# Katalog

The Katalog is the catalog of solved runs that the app reads. This folder is where its
entries are written and reviewed: one self-contained YAML file per run, named
`<id>.yaml`. The schema is in `src/pypsa_app/backend/schemas/katalog.py`.

## Adding an entry

Open a pull request that adds `katalog/<id>.yaml`, and hand the result files to the
maintainers, who review and publish them. A file's `path` is relative to the run
(`networks/solved_2030.nc`), and only `.nc` networks are accepted. A changed entry needs
a higher `version`.

Solve an entry from a clean source version and an empty cache, so that `source.commit`
and `config` are all it takes to solve it again. `nwe-power-50` is the one exemption: it
is a test entry, and its `known_issues` name the two uncommitted changes it was solved
with.

## The bucket

The published files are in a public bucket that only maintainers write to. It holds data
alone: user content and HTML never go into it. Without an `index.json`, publishing refuses a
bucket that holds other objects under `objects/`, and nothing is deleted.

## Publishing

Maintainers publish with the write key in `KATALOG_S3_ENDPOINT`, `KATALOG_S3_BUCKET`,
`KATALOG_S3_REGION`, `KATALOG_S3_ACCESS_KEY_ID` and `KATALOG_S3_SECRET_ACCESS_KEY`.

| Command | Does |
| --- | --- |
| `pypsa-app katalog files DIR` | prints the `files:` block for the `.nc` files under `DIR` |
| `pypsa-app katalog publish katalog/<id>.yaml --files DIR` | checks, converts and uploads; reads `DIR/<id>/<path>` |
| `pypsa-app katalog withdraw <id> --reason TEXT` | takes a run out of the Katalog |
| `pypsa-app katalog clean` | deletes the objects no run has named for 30 days |

A checkout's `results/` fits `--files`. Superseding a published version needs
`--reason TEXT`. All commands but `files` take `--dry-run`.
