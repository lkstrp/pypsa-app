# Glossary

The words the store, the cluster tier and the run lifecycle use. Each term is defined once here
and the other docs link to it.

## Store

The content-addressed storage a deployment shares: blobs named by their SHA-256, plus the
snapshots that list them. In server mode the store lives in the bucket. The layout is in
[backends.md](backends.md#the-bucket-layout).

## Bucket

The S3-compatible object bucket that holds the store. A server deployment requires one. Local
mode has none, so it keeps no snapshots. A cluster run there sends the project folder and brings
back what the run changed
([Without a bucket](backends.md#without-a-bucket-the-project-folder)).

## Site tier

The content-addressed directory a compute site keeps next to its work: the hub's store directory
on the hub, `<remote_root>/.cache` on a Slurm cluster. Files a site materialises or produces
sit there as blobs and the workdir links into them, so a blob is held once per site.

## Template

The published source of a registered model's workflow: a depth-1 tree of its files that a
server project binds at creation. A template is read-only and holds no history.

## Fill

The one-time step that gives a template-bound project its own source: the template's files and a
git history of one commit, written into the project's workdir and recorded as a snapshot. That
commit starts the project history, and edits made before the fill are committed on top. It runs
on the first need for the source and never again. See
[workdirs](workdirs.md#unfilled-and-filled-projects).

## Project history

The git commits the app keeps on top of the commit a project started from: on a branch of its own
in an app-owned project, on `refs/pypsa-app/projects/<project id>/history` in a registered directory. It can be
[downloaded](workdirs.md#download-the-history) as one git bundle. See
[workdirs](workdirs.md#history).

## Turn commit

A commit of the files an assistant turn changed or added, except ignored ones, authored by the
assistant identity on behalf of the user. A turn that starts a run also commits before that run, so
it can have more than one. The subject names the changed files, not the reply's text. A turn that
changed none has no commit.

## Outside commit

The commit of changed and new files, except ignored ones, that came from outside a turn, such as
an upload or a run writing into the project, authored by the user it is credited to.

## Outside change

The subject of the [outside commit](#outside-commit) that records a commit, branch switch, amend or
reset the user made in a registered directory. It has the user's new HEAD as second parent and leaves
the user's branches, HEAD and index untouched. See [workdirs](workdirs.md#history).

## Plain folder

A registered folder without git of its own, which includes a subfolder of a repository. Viewing
networks, uploads and chat work there; runs, diffs, history, undo and forks do not. See
[workdirs](workdirs.md#folders-without-git).

## Run folder

`runs/<run id>/` in a project's tree: the config a run reads and the record of its command, image
and data inputs. The app writes and commits it at dispatch, unless the workflow ignores `runs/`.
It is not the `run_folder` of a run or network, which names the folder under `results/` a run writes to.
See [workdirs](workdirs.md#run-folder).

## Snapshot

One version of a project's tree: every file by path, content hash, size, mtime and mode, plus the
checkout's commit and a git bundle of its history. For a project filled from a template the bundle holds only
what the project added, and a restore needs the template's bundle first. A snapshot holds no bytes
itself, only names of blobs.

## Pointer

A small file in the output cache's `index/` that names the blob a cached rule output has. A
cache hit links the output to that blob instead of copying it.

## Output cache

The shared cache of rule outputs keyed by the rule's inputs. A hit skips the rule and links its
outputs from the site tier. See [the shared output cache](backends.md#the-shared-output-cache).

## Proposal

What a site sends after a run: the run's tree as a snapshot against the version the site started
from, plus the blobs the bucket does not hold yet. The hub merges a proposal into the project's
current version by path ownership and answers with the version that results. A proposal that
cannot be delivered stays pending and is retried. A run token proposes only while its run is live
or its delivery is still pending (`delivery` `pending`); a token of any other run is refused with 403.

## Document

A report, a map, a chart or a table of a project, stored as a name, a kind and a list of versions.
Its id and its address `<kind>:<id>` never change. All kinds share one service, one set of routes
under `/projects/{id}/documents` and one set of assistant tools.

## Document version

A document's body at one save, numbered from 1; the highest number is the current state. A version
records its author, whether the assistant wrote it and the chat it came from. A save names the
version it was made from and is refused when a newer one exists. Restore writes an old body as a
new version. Undo of a turn deletes a document only that turn wrote, and gives any other a
new version by the user who undid it. A chart only that turn wrote stays while a board or a report
uses it, when someone kept it, or unlisted when the turn's reply shows it. A document changed since
the turn is left alone.

## Chart address

The one name of a chart wherever it is shown: `chart:<id>` for its newest version, `chart:<id>@<n>`
for one version, or a board place for a built-in figure nobody adjusted. Chats, boards and reports
hold the address and no definition. See [one chart, one address](charts.md#one-chart-one-address).

## Table

A document that holds a query over networks or one input file and never data. It is drawn live as
columns and rows, at most 1,000 of them. See [tables](charts.md#tables).

## Item tab

The stage tab of one chart or table, named by its address. It shows the current version. See
[item tab](charts.md#item-tab).

## Listed chart

A chart, or likewise a table, that the project's lists show and that outlives the chat that drew
it. A chart drawn in chat becomes listed when a board or a report shows it or when someone keeps it. Undo of the turn
that drew or listed it takes it off the lists again, unless a board or a report still uses it or
someone kept it.

## Version

A snapshot's number within its project. The next version is always the current one plus 1. A
proposal carries the version it started from, so a merge shows as a gap between that and the
version it produced.

## Eviction

Deleting tier objects, workdirs or environments that are idle or over a cap. The hub demotes:
it deletes blobs and leaves the workdir links dangling, to be fetched again when opened. A
compute site also drops idle mirrors and environments. A blob a live run links or an undelivered
proposal names is never evicted. See [workdirs.md](workdirs.md#eviction-and-retention).

## Retention

Which snapshot versions are kept: every version for N days (30) after a newer one replaced it, the
newest K run versions (10) whatever their age, the current version always, pinned versions forever.

## Collector

The worker job that deletes bucket blobs no retained snapshot, cache pointer, run log or pending
upload names, once a blob has been unreachable for 7 days. So after a delete the files stay in the
bucket for 7 days, and their names as long as the operator keeps backups of the database.

## Backup

A dump of the database plus the server's configuration. The bucket keeps the project files a
backup of the last 14 days names, so the two bring a server back. See [backup.md](backup.md).

## Katalog

The catalog of solved runs the app reads from `katalog.url`, a public bucket that only maintainers
write to. Its entries are reviewed in the repo's [katalog/](../katalog/README.md) folder.

## Run (Katalog)

One item of the Katalog: a solved model setup with its config, networks and records, at a version.
Attaching it places its files under `katalog/<run>/` in a project. It is not a run the app executes.
