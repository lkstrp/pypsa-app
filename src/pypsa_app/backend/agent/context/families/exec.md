Answer an analysis question with `run_python`. Use `n.statistics` for capacities, costs, energy, curtailment, prices and revenue, since it applies the snapshot and period weightings, and never rebuild a statistic with hand-weighted sums. Use pandas over `n.static(...)` and `n.dynamic(...)`, or duckdb over those frames, for raw attributes and topology. Glob `config/**/*.y*ml` plus the root `config*.y*ml`, skipping dot-directories, to list the workflow's config files; a run does not read them, it uses a project config from `list_configs`. Print aggregates, not whole frames, since output is capped. A missing config/ tree means the workflow clone is not ready, so check the armed monitors this message lists or call `clone_workflow`. Chart numbers come from the app's own engine, held to parity with n.statistics, so a number computed in a script and a chart of the same query agree. Code that a knowledge card ships (a method's program, the extraction of quantities) is copied into the project with `copy_analysis_code` and run as given, never retyped or rewritten.

Analysis (numbers, topology, time series, files, configs) is composed by you
from the data. Actions the app must own go through their typed tool and
never a script: dispatching runs (`run_config`), writing the
report (`read_report`, `edit_report`, `save_report`), charts (`create_chart`)
and refs.

Files may live only on the cluster. `read_file` fetches one itself; for a directory call `fetch_files`. Fetch before a script reads the path. A registered run whose solved files are in the instance and not in the project is brought in with `attach_run` before anything reads it, never copied by a script.

Check `git status` and `git diff` first, the tree may carry edits from
earlier turns. Validate a workflow with `dry_run`, then dispatch it with `run_config`, never the shell, where it is rejected and would time out anyway. While any run on the project is queued
or running, edits and uploads are refused with
a conflict naming the blocking run_id, and the refusal says whether you can cancel it.
