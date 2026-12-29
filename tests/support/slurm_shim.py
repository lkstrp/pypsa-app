"""Fake `ssh`, `srun` and Slurm client binaries for the slurm-ssh backend.

`write_slurm_shims` drops these onto a directory tests put ahead of `ssh` and
the Slurm client commands on `PATH`, standing in for both the cluster's
control commands and the system `ssh`/`rsync` transport `SshSession` drives,
so the SshSession and slurm_ssh adapter tests never need a real cluster.

The fake `ssh` drops every connection option and the `user@host` word, then
runs whatever is left as a local shell command -- so `ssh <opts> host cmd...`
behaves exactly like `cmd...` run locally, and rsync's own `ssh <opts> host
rsync --server ...` invocation (through `SshSession.rsync`'s `-e`) runs a
real local `rsync --server`, giving genuine rsync semantics in tests.
"""

from __future__ import annotations

import shlex
import shutil
import stat
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Literal

__all__ = [
    "cut_rsync",
    "record_sends",
    "write_slurm_profile",
    "write_slurm_shims",
]

# Drops "-o X" / "-i X" / "-l X" / "-p X" / "-F X" pairs, any other "-flag",
# and the first remaining bare word (the ssh target), then execs the rest as
# a local shell command. `stat -c %s`/`stat -c %Y` and `find ... -printf` are
# GNU-only, and `setsid` does not exist at all on Darwin, so on Darwin (this
# repo's dev machine) all three are shadowed by shell functions first (the
# `setsid` one just backgrounds and disowns, close enough for a test).
# Every other command the production code runs (`tail -c +N`, `head -c N`,
# `base64 -w0`, `xargs -r`) already behaves the same on both userlands.
_SSH_SCRIPT = """#!/bin/bash
remaining=()
target_seen=0
skip_next=0

# Only strip "-o X" / bare-flag connection options ahead of the target word.
# Once the target is seen, every remaining word (even one starting with "-",
# like rsync's own "--server") belongs to the remote command verbatim.
for arg in "$@"; do
    if [ "$target_seen" -eq 1 ]; then
        remaining+=("$arg")
        continue
    fi
    if [ "$skip_next" -eq 1 ]; then
        skip_next=0
        continue
    fi
    case "$arg" in
        -o|-i|-l|-p|-F)
            skip_next=1
            ;;
        -*)
            ;;
        *)
            target_seen=1
            ;;
    esac
done

cmd="${remaining[*]}"
printf '%s\\n' "ssh $cmd" >> __CALLS_LOG__

prelude=""
if [ "$(uname -s)" = "Darwin" ]; then
    prelude='
stat() {
    if [ "$1" = "-c" ] && [ "$2" = "%s" ]; then
        shift 2
        command stat -f %z "$@"
    elif [ "$1" = "-c" ] && [ "$2" = "%Y" ]; then
        shift 2
        command stat -f %m "$@"
    else
        command stat "$@"
    fi
}
find() {
    local args=()
    local printf_fmt=""
    while [ "$#" -gt 0 ]; do
        if [ "$1" = "-printf" ]; then
            printf_fmt="$2"
            shift 2
            continue
        fi
        args+=("$1")
        shift
    done
    if [ -z "$printf_fmt" ]; then
        command find "${args[@]}"
        return
    fi
    case "$printf_fmt" in
        "%f\\n")
            command find "${args[@]}" -exec basename {} \\;
            ;;
        "%P\\t%T@\\n")
            local start="${args[0]}"
            command find "${args[@]}" -print | while IFS= read -r p; do
                rel="${p#$start}"
                rel="${rel#/}"
                mtime=$(command stat -f %m "$p")
                printf "%s\\t%s\\n" "$rel" "$mtime"
            done
            ;;
        "%y\\0%s\\0%T@\\0%p\\0")
            command find "${args[@]}" -print0 | while IFS= read -r -d "" p; do
                if [ ! -e "$p" ] && [ -L "$p" ]; then
                    printf "l\\0%s\\0%s\\0%s\\0" 0 0 "$p"
                    continue
                fi
                if [ -d "$p" ]; then t=d; else t=f; fi
                printf "%s\\0%s\\0%s\\0%s\\0" "$t" "$(command stat -L -f %z "$p")" \\
                    "$(command stat -L -f %m "$p")" "$p"
            done
            ;;
        "%P\\0%y\\0%s\\0%T@\\0%C@\\0%i\\0%l\\0%Y\\0")
            command find "${args[@]}" -print0 | while IFS= read -r -d "" p; do
                if [ -L "$p" ]; then t=l; l=$(readlink "$p"); else t=f; l=""; fi
                if [ -e "$p" ]; then to=f; else to=N; fi
                read -r s m c i <<< "$(command stat -f "%z %Fm %Fc %i" "$p")"
                printf "%s\\0%s\\0%s\\0%s\\0%s\\0%s\\0%s\\0%s\\0" \\
                    "${p#./}" "$t" "$s" "$m" "$c" "$i" "$l" "$to"
            done
            ;;
        "%l\\0%p\\0")
            command find "${args[@]}" -type l -print0 | while IFS= read -r -d "" p; do
                printf "%s\\0%s\\0" "$(readlink "$p")" "$p"
            done
            ;;
        *)
            command find "${args[@]}"
            ;;
    esac
}
command -v sha256sum >/dev/null || sha256sum() { shasum -a 256 "$@"; }
setsid() {
    if [ "$1" = "-f" ]; then
        shift
    fi
    "$@" &
    disown
}
'
fi

exec bash -c "$prelude$cmd"
"""


def _log_script(prog: str, directory: Path) -> str:
    log_path = shlex.quote(str(directory / "calls.log"))
    return f"""#!/bin/bash
printf '%s\\n' "{prog} $*" >> {log_path}
exit 0
"""


def _srun_script(directory: Path) -> str:
    log_path = shlex.quote(str(directory / "calls.log"))
    return f"""#!/bin/bash
printf '%s\\n' "srun $*" >> {log_path}
while [ "${{1#--}}" != "$1" ]; do
    shift
done
exec "$@"
"""


# Stands in for coreutils `timeout [--kill-after=N] DURATION cmd...`, absent on Darwin.
_TIMEOUT_SCRIPT = """#!/bin/bash
kill_after=0
while [ "${1#--}" != "$1" ]; do
    case "$1" in
        --kill-after=*) kill_after="${1#*=}" ;;
    esac
    shift
done
duration="$1"
shift
marker="$(mktemp)"
"$@" &
pid=$!
(
    sleep "$duration"
    echo fired > "$marker"
    kill -TERM "$pid" 2>/dev/null
    sleep "$kill_after"
    kill -KILL "$pid" 2>/dev/null
) >/dev/null 2>&1 &
watchdog=$!
wait "$pid"
status=$?
# Stop the subshell first, else killing its `sleep` lets it carry on and fire.
kill -STOP "$watchdog" 2>/dev/null
pkill -P "$watchdog" 2>/dev/null
kill -KILL "$watchdog" 2>/dev/null
if [ -s "$marker" ]; then
    status=124
fi
rm -f "$marker"
exit "$status"
"""


def _ssh_script(directory: Path) -> str:
    log_path = shlex.quote(str(directory / "calls.log"))
    return _SSH_SCRIPT.replace("__CALLS_LOG__", log_path)


def _squeue_script(directory: Path) -> str:
    log_path = shlex.quote(str(directory / "calls.log"))
    squeue_path = shlex.quote(str(directory / "squeue.txt"))
    fail = shlex.quote(str(directory / "squeue.fail"))
    late = shlex.quote(str(directory / "squeue.late"))
    return f"""#!/bin/bash
printf '%s\\n' "squeue $*" >> {log_path}
[ -f {fail} ] && exit 1
if [ -f {squeue_path} ]; then
    cat {squeue_path}
fi
if [ -f {late} ]; then
    cat {late} >> {squeue_path}
    rm -f {late}
fi
exit 0
"""


def _scancel_script(directory: Path) -> str:
    log_path = shlex.quote(str(directory / "calls.log"))
    squeue_path = shlex.quote(str(directory / "squeue.txt"))
    sticky = shlex.quote(str(directory / "scancel.sticky"))
    return f"""#!/bin/bash
printf '%s\\n' "scancel $*" >> {log_path}
if [ ! -f {sticky} ] && [ -f {squeue_path} ]; then
    awk -v ids=" $* " 'index(ids, " " $1 " ") == 0' {squeue_path} > {squeue_path}.new
    mv {squeue_path}.new {squeue_path}
fi
exit 0
"""


def _sacct_script(directory: Path) -> str:
    log_path = shlex.quote(str(directory / "calls.log"))
    answer = shlex.quote(str(directory / "sacct.txt"))
    fail = shlex.quote(str(directory / "sacct.fail"))
    return f"""#!/bin/bash
printf '%s\\n' "sacct $*" >> {log_path}
[ -f {fail} ] && exit 1
[ -f {answer} ] && cat {answer}
exit 0
"""


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content)
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def write_slurm_shims(directory: Path) -> Path:
    """Write executable `ssh`, `srun`, `scancel`, `squeue`, `sinfo`, `timeout` shims.

    `ssh` (the remote command it was handed), `scancel`, `squeue` and `sinfo`
    append their argv, one call per line, to `<directory>/calls.log`.
    `squeue` then prints `<directory>/squeue.txt` when it exists, else nothing,
    exits 1 when `squeue.fail` exists, and appends `squeue.late` to
    `squeue.txt` once, after its first print (a submission landing late).
    `scancel` drops the lines of the ids it got from `squeue.txt`, unless
    `scancel.sticky` exists.
    `sacct` logs its argv, then prints `<directory>/sacct.txt` when it exists and
    exits 1 when `sacct.fail` exists.
    `srun` logs its args the same way, drops leading `--` options and `exec`s
    the rest.
    """
    directory.mkdir(parents=True, exist_ok=True)
    _write_executable(directory / "ssh", _ssh_script(directory))
    _write_executable(directory / "scancel", _scancel_script(directory))
    _write_executable(directory / "sinfo", _log_script("sinfo", directory))
    _write_executable(directory / "squeue", _squeue_script(directory))
    _write_executable(directory / "sacct", _sacct_script(directory))
    _write_executable(directory / "srun", _srun_script(directory))
    _write_executable(directory / "timeout", _TIMEOUT_SCRIPT)
    return directory


# Copies at most argv[1] bytes as they come, over openrsync's non-blocking pipes.
_PASS = (
    "perl -e '$n=shift; while ($n > 0) "
    '{ vec($v="", 0, 1)=1; select($v, undef, undef, undef); '
    "$r=sysread(STDIN, $b, $n); next if !defined $r and $!{EAGAIN}; last unless $r; "
    "for ($o=0; $o < $r; $o += $w || 0) "
    "{ $w=syswrite(STDOUT, $b, $r-$o, $o) or select(undef, undef, undef, 0.01) } "
    "$n -= $r }'"
)


def cut_rsync(
    shim_dir: Path,
    cut: Path,
    after: int,
    *,
    only: Literal["send", "fetch"] | None = None,
    once: bool = False,
) -> None:
    """Drop rsync connections after `after` bytes while the file `cut` exists.

    `only` cuts one direction, `once` removes `cut` with the first drop.
    """
    ssh = shim_dir / "ssh"
    real = shim_dir / "ssh.real"
    if not real.exists():
        ssh.rename(real)
    direction = {
        None: "true",
        "send": '[[ "$*" != *"--sender"* ]]',
        "fetch": '[[ "$*" == *"--sender"* ]]',
    }[only]
    drop = f'rm -f "{cut}"' if once else ":"
    _write_executable(
        ssh,
        "#!/bin/bash\n"
        f'if [ -f "{cut}" ] && [[ "$*" == *"--server"* ]] && {direction}; then\n'
        f'    n=$(cat "{cut}")\n'
        f"    {drop}\n"
        '    if [[ "$*" == *"--sender"* ]]; then\n'
        f'        "{real}" "$@" | {_PASS} "$n"\n'
        "    else\n"
        f'        {_PASS} "$n" | "{real}" "$@"\n'
        "    fi\n"
        "    exit 255\n"
        "fi\n"
        f'exec "{real}" "$@"\n',
    )
    cut.write_text(str(after))


def record_sends(shim_dir: Path) -> Callable[[], list[set[str]]]:
    """Note the file list of each rsync toward the cluster, and return the reader.

    `shim_dir` must be on `PATH` ahead of the real rsync.
    """
    real = shutil.which("rsync")
    assert real is not None
    sends = shim_dir / "sends"
    sends.mkdir()
    _write_executable(
        shim_dir / "rsync",
        f"""#!/bin/sh
for arg in "$@"; do last=$arg; done
case "$last" in *:*)
  for arg in "$@"; do
    case "$arg" in --files-from=*)
      cp "${{arg#--files-from=}}" "$(mktemp {shlex.quote(str(sends))}/XXXXXX)" ;;
    esac
  done ;;
esac
exec {shlex.quote(real)} "$@"
""",
    )

    def read() -> list[set[str]]:
        lists = [file.read_bytes().split(b"\0") for file in sends.iterdir()]
        for file in sends.iterdir():
            file.unlink()
        return [{n.decode().removeprefix("/") for n in ns if n} for ns in lists]

    return read


def write_slurm_profile(
    config_home: Path,
    *,
    name: str = "slurm",
    partition: str | None = None,
    account: str | None = None,
    filename: str = "config.yaml",
) -> Path:
    """Write `<config_home>/snakemake/<name>/<filename>` and return the file."""
    resources = []
    if partition is not None:
        resources.append(f"slurm_partition={partition}")
    if account is not None:
        resources.append(f"slurm_account={account}")
    lines = ["executor: slurm", "jobs: 4"]
    if resources:
        lines.append("default-resources:")
        lines.extend(f"  - {item}" for item in resources)
    path = config_home / "snakemake" / name / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path
