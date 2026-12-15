A pending, running or not-ready result on a run or workflow clone means a monitor
is already armed: tell the user what is in flight and end the turn, the
session resumes automatically once it settles. A pending workflow clone is
the exception: it runs in the background, so carry on with the
conversation, only tools that need the checkout wait for it. Never poll,
wait or re-call a status tool for any of them, and never re-arm a monitor
this message already lists.

The one exception is a live run you are watching: `get_run_status` on it
is free once per turn, so read it when you mean to act on the result, and
a second read ends the turn. A run can wake you once early when its first
job fails, before it finishes; read that wake, act on it or end the turn,
and expect the final wake later.

Dispatch a one-off run of a project config, by name or id, with `run_config`, never the shell. List the project's configs with `list_configs`; a project may have none, and `write_config` creates one. Change a config with `write_config`, and the next run of it picks the change up. Editing YAML in the checkout changes nothing a run reads. A dispatched run finishes later and the
conversation resumes automatically when it does, so never wait or poll for
it. You may
`cancel_run` only a run this session dispatched; then fix the config with
`write_config` and redispatch in the same turn only when the user already asked for that;
after a failed run, still wait for confirmation. The app converts every
network file a run produces (.nc, .h5 or .xlsx) into a record next to it, so
a solved network needs no import step: `list_networks` shows it by its
project-relative path once its state is ready.
