"""The z3 site sweep, one POSIX shell run over ssh per hub sweep pass.

The login node has no python, so the Task 6 rules of `runner._sitesweep` are
restated in `sh`: an object's last use is the later of its use record's mtime and its
ctime, idle objects go first and then the least recently used down to the cap. The
rules apply to three things under the remote root: the cluster tier's blobs in
`.cache/objects`, the `<name>-<digest>` mirrors and the pixi envs in `envs/<hash>`.

The worker supplies what is live as a plan file, `M <mirror>` per live mirror and
`E <hash>` per env to keep (`ENVS` marks the env list as known, without it no env is
touched). The script adds the blobs linked from a live mirror, the blobs named by a
live mirror's staged `snapshot.json` rows and by each undelivered `proposal.json`
under a mirror's run control directories, found with `grep -o`.

One line per outcome on stdout: `D object <hash> <bytes>`, `D mirror <path>`,
`D env <hash>`, `K <bytes>` for the blob bytes left, `SKIP <reason>`.
"""

from __future__ import annotations

import math
import shlex
from dataclasses import dataclass

# The plan file's lines.
MIRROR_PREFIX = "M "
ENV_PREFIX = "E "
ENVS_KNOWN = "ENVS"

SCRIPT = r"""
root=$1 budget=$2 cap=$3 idle=$4 plan=$5 now=$6
cd "$root" 2>/dev/null || exit 0
[ -f "$plan" ] || { echo "SKIP no plan file"; exit 0; }
case $cap$idle in *[!0-9]*) echo "SKIP bad limits"; exit 0 ;; esac
work=$(mktemp -d 2>/dev/null) || { echo "SKIP cannot create a work directory"; exit 0; }
held=
# The EXIT trap drops the work directory and only the env lock this script took,
# as `held` is set after our own `mkdir`. TERM and INT exit through it.
trap 'rm -rf "$work"; [ -z "$held" ] || rmdir "$held" 2>/dev/null' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
deadline=$(($(date +%s) + budget))
within() { [ "$(date +%s)" -lt "$deadline" ]; }
newer() { awk -v a="$1" -v b="$2" 'BEGIN { exit !(a + 0 > b + 0) }'; }
# A mirror with a run that has no exitcode, or a proposal that is not delivered.
busy() {
    for c in "$1"/.pypsa-app/runs/*/; do
        [ -d "$c" ] || continue
        [ -s "${c}exitcode" ] || return 0
        [ -f "${c}proposal.json" ] || continue
        [ -e "${c}delivered.json" ] || return 0
    done
    return 1
}
# Blobs named by an undelivered proposal, in any mirror.
scan_proposals() {
    for p in ./*/.pypsa-app/runs/*/proposal.json; do
        [ -f "$p" ] || continue
        [ -e "${p%/*}/delivered.json" ] && continue
        grep -oE '[0-9a-f]{64}' "$p" >> "$work/protect"
    done
}
started=$now
cutoff=$((now - idle * 86400))
: > "$work/protect"
: > "$work/live"
sed -n 's/^M //p' "$plan" > "$work/mirrors"

# The plan's mirrors and every busy one: a run the plan lacks still links blobs.
cp "$work/mirrors" "$work/scan"
for m in ./*-????????; do
    [ -d "$m" ] && [ ! -L "$m" ] || continue
    case ${m##*-} in *[!0-9a-f]*) continue ;; esac
    busy "$m" && echo "$m" >> "$work/scan"
done

# Blobs a live mirror links, by objects/ path or through the output cache's pointers. A
# `find` that fails could have missed links, so the blob pass is skipped then. A
# directory the busy mirror removes mid-walk is no failure.
while IFS= read -r m; do
    [ -d "$m" ] || continue
    echo "$m" >> "$work/live"
    find "$m" -ignore_readdir_race -type l -printf '%l\n' 2>/dev/null ||
        : > "$work/unreadable"
done < "$work/scan" > "$work/targets"
grep -E '/objects/[0-9a-f]{2}/[0-9a-f]{64}$' "$work/targets" |
    grep -oE '[0-9a-f]{64}$' >> "$work/protect"
sed -n 's#.*/output-cache/##p' "$work/targets" | sort -u |
    while IFS= read -r rel; do
        if [ -f ".cache/index/$rel" ]; then
            cat ".cache/index/$rel"
        elif [ -d ".cache/index/$rel" ]; then
            find ".cache/index/$rel" -type f -exec cat {} +
        fi
    done 2>/dev/null | awk 'NF { print $1 }' >> "$work/protect"

# Blobs a live mirror's staged rows name, pushed before it materialises.
while IFS= read -r m; do
    for r in "$m"/.pypsa-app/runs/*/snapshot.json; do
        [ -f "$r" ] && grep -oE '[0-9a-f]{64}' "$r"
    done
done < "$work/live" >> "$work/protect"

scan_proposals

# Blobs, idle first and then least recently used down to the cap.
tier=.cache
if [ -d "$tier/objects" ] && [ -e "$work/unreadable" ]; then
    echo "SKIP unreadable mirror"
elif [ -d "$tier/objects" ] && within; then
    {
        [ -d "$tier/uses" ] && find "$tier/uses" -type f -printf 'U %T@ %f\n'
        find "$tier/objects" -type f -printf 'O %C@ %s %f\n'
    } 2>/dev/null | awk '
        $1 == "U" { u[$3] = $2; next }
        $1 == "O" && length($4) == 64 && $4 ~ /^[0-9a-f]+$/ {
            l = $2
            if (($4 in u) && u[$4] + 0 > l + 0) l = u[$4]
            printf "%.0f %s %s\n", l, $3, $4
        }' | sort -n > "$work/blobs"
    pick() {
        awk -v now="$now" -v idle="$idle" -v cap="$cap" '
            FILENAME == ARGV[1] { p[$1] = 1; next }
            { n++; last[n] = $1; size[n] = $2; dg[n] = $3; total += $2 }
            END {
                print "T", total
                for (i = 1; i <= n; i++) {
                    if (dg[i] in p) continue
                    if (!(idle > 0 && now - last[i] > idle * 86400)) continue
                    print "I", dg[i], size[i]
                }
                for (i = 1; i <= n && cap > 0; i++)
                    if (!(dg[i] in p)) print "C", dg[i], size[i]
            }' "$work/protect" "$work/blobs" > "$work/victims"
    }
    # A proposal written while the list was built names blobs it is about to deliver:
    # scan again before picking, so the cap takes the next least recently used instead.
    scan_proposals
    pick
    kept=0
    : > "$work/gone"
    # Idle victims ("I") go first, then the least recently used ("C") while the tier
    # is over the cap, counting only what was really deleted.
    while read -r k d s; do
        if [ "$k" = T ]; then kept=$d; continue; fi
        within || break
        if [ "$k" = C ]; then
            [ "$kept" -gt "$cap" ] || break
            grep -qxF "$d" "$work/gone" && continue
        fi
        o=$tier/objects/${d%"${d#??}"}/$d
        r=$tier/uses/${d%"${d#??}"}/$d
        [ -e "$o.partial" ] && continue
        c=$(find "$o" -printf '%C@\n' 2>/dev/null) || continue
        newer "$c" "$started" && continue
        # A use within the touch interval of the start may have skipped its touch.
        if u=$(find "$r" -printf '%T@\n' 2>/dev/null) &&
            newer "$u" "$((started - 3600))"; then
            continue
        fi
        rm -f "$o" || continue
        rm -f "$r"
        echo "$d" >> "$work/gone"
        kept=$((kept - s))
        echo "D object $d $s"
        # A deleted blob drops its whole cache entry, a partial one restores wrong.
        if [ -d "$tier/index" ]; then
            grep -rlE "^$d " "$tier/index" 2>/dev/null | while IFS= read -r ptr; do
                key=${ptr#"$tier"/index/}; key=${key%%/*}
                rm -rf "$tier/output-cache/$key" "$tier/index/$key"
            done
        fi
    done < "$work/victims"
    echo "K $kept"
fi

# Mirrors that are not live, have no live run or undelivered proposal, and are idle.
for m in ./*-????????; do
    [ "$idle" -gt 0 ] && [ -d "$m" ] && [ ! -L "$m" ] || continue
    within || break
    case ${m##*-} in *[!0-9a-f]*) continue ;; esac
    full=$(cd "$m" && pwd -P) || continue
    grep -qxF -e "$m" -e "$root/${m#./}" -e "$full" "$work/mirrors" && continue
    busy "$m" && continue
    newest=$(find "$m" -printf '%T@\n%C@\n' 2>/dev/null | sort -n | tail -n 1)
    [ -n "$newest" ] || continue
    newer "$newest" "$cutoff" && continue
    rm -rf "$m" && echo "D mirror $root/${m#./}"
done

# Envs that no snapshot's lock names, that are idle, and that no install holds.
if [ "$idle" -gt 0 ] && grep -qx ENVS "$plan" && [ -d envs ]; then
    sed -n 's/^E //p' "$plan" > "$work/keep"
    # Trash a failed removal left: finish it, whatever the keep set says.
    for g in envs/.gone-*; do
        [ -d "$g" ] && [ ! -L "$g" ] || continue
        within || break
        d=${g#envs/.gone-}
        [ ${#d} -eq 64 ] || continue
        case $d in *[!0-9a-f]*) continue ;; esac
        rm -rf "$g"
        [ -e "$g" ] || echo "D env $d"
    done
    for e in envs/*; do
        within || break
        d=${e#envs/}
        [ -d "$e" ] && [ ! -L "$e" ] && [ ${#d} -eq 64 ] || continue
        case $d in *[!0-9a-f]*) continue ;; esac
        grep -qxF "$d" "$work/keep" && continue
        t=$(find "$e/ready" -printf '%T@\n' 2>/dev/null) || continue
        newer "$t" "$cutoff" && continue
        mkdir "envs/$d.lock" 2>/dev/null || continue
        held=envs/$d.lock
        # A reuse may have touched `ready` since the check above.
        if t=$(find "$e/ready" -printf '%T@\n' 2>/dev/null) && ! newer "$t" "$cutoff" &&
            [ ! -e "envs/.gone-$d" ] && mv "$e" "envs/.gone-$d" 2>/dev/null; then
            # `ready` is never touched, the env is out of sight under its trash name.
            rm -rf "envs/.gone-$d"
            [ -e "envs/.gone-$d" ] || echo "D env $d"
        fi
        rmdir "$held"
        held=
    done
fi
"""


@dataclass(frozen=True)
class SweepReport:
    """What one pass deleted, `skip_reason` when it did not run at all."""

    objects: int = 0
    object_bytes: int = 0
    mirrors: int = 0
    envs: int = 0
    kept_bytes: int | None = None
    skip_reason: str | None = None


def plan_text(protect_mirrors: list[str], keep_envs: list[str] | None) -> str:
    """Build the plan file for the live mirrors and the env keep-set.

    A keep-set of None keeps all envs.
    """
    lines = [f"{MIRROR_PREFIX}{m}" for m in protect_mirrors]
    if keep_envs is not None:
        lines.append(ENVS_KNOWN)
        lines.extend(f"{ENV_PREFIX}{h}" for h in keep_envs)
    return "".join(f"{line}\n" for line in lines)


def sweep_command(
    remote_root: str,
    plan_path: str,
    *,
    budget: float,
    cap_bytes: int | None,
    idle_days: int,
    now: int,
) -> str:
    """Build the shell command running the sweep over `remote_root`.

    It runs within `budget` seconds. `cap_bytes` of None disables the cap. The script
    stops taking new deletions at the deadline, and `timeout` cuts the one in hand.
    """
    return (
        f"timeout {budget} sh -c {shlex.quote(SCRIPT)} sh "
        f"{shlex.quote(remote_root)} {math.ceil(budget)} {cap_bytes or 0} "
        f"{idle_days} {shlex.quote(plan_path)} {now}"
    )


def parse_report(stdout: str) -> SweepReport:
    """Count the pass's outcome lines, so a pass cut by its budget still reports."""
    objects = object_bytes = mirrors = envs = 0
    kept: int | None = None
    reason = None
    for line in stdout.splitlines():
        parts = line.split(" ")
        if parts[0] == "D" and len(parts) == 4 and parts[1] == "object":  # noqa: PLR2004
            objects += 1
            object_bytes += int(parts[3]) if parts[3].isdigit() else 0
        elif parts[0] == "D" and len(parts) >= 3 and parts[1] == "mirror":  # noqa: PLR2004
            mirrors += 1
        elif parts[0] == "D" and len(parts) == 3 and parts[1] == "env":  # noqa: PLR2004
            envs += 1
        elif parts[0] == "K" and len(parts) == 2 and parts[1].lstrip("-").isdigit():  # noqa: PLR2004
            kept = int(parts[1])
        elif line.startswith("SKIP "):
            reason = line.removeprefix("SKIP ").strip()
    return SweepReport(objects, object_bytes, mirrors, envs, kept, reason)
