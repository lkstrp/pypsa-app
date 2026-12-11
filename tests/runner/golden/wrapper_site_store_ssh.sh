#!/bin/bash
CTL=/work/p/.pypsa-app/runs/job-1
echo $$ > "$CTL/pid"
( while kill -0 "$$" 2>/dev/null; do touch "$CTL/heartbeat"; sleep 5; done ) </dev/null >/dev/null 2>&1 &
HEARTBEAT_PID=$!
export TMPDIR="$CTL/tmp"
mkdir -p "$TMPDIR"
ORIG_PYTHONPATH="${PYTHONPATH:-}"
export PYTHONPATH="$CTL/plugin${PYTHONPATH:+:$PYTHONPATH}"
if ! /opt/pixi install >> "$CTL/stdout.log" 2>&1; then
    printf '%s\n' 'pixi install failed for the workflow environment (see the run log)' > "$CTL/reason"
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    echo 1 > "$CTL/exitcode"
    exit 1
fi
if ! /opt/pixi run --no-install python -c "import snakemake_logger_plugin_pypsa_app" >> "$CTL/stdout.log" 2>&1; then
    printf '%s\n' 'the pypsa-app Snakemake logger plugin could not be loaded in the workflow environment; Snakemake 9 or newer on Python 3.12 or newer is required (see the run log)' > "$CTL/reason"
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    echo 1 > "$CTL/exitcode"
    exit 1
fi
CACHE_ARGS=()
LOGGER_ARGS=(
    --logger pypsa-app --logger-pypsa-app-events "$CTL/events.jsonl"
)
if ! PYTHONPATH="$CTL/snapshot" /opt/pixi run --no-install python -m pypsa_app_snapshot materialise --workdir /work/p --tier /tier --rows "$CTL/snapshot.json" --project proj --retrieved data --retrieved cutouts --lazy 'big/*' >> "$CTL/stdout.log" 2>&1; then
    printf '%s\n' 'materialising the project'"'"'s current version failed' > "$CTL/reason"
    kill "$HEARTBEAT_PID" 2>/dev/null || true
    echo 1 > "$CTL/exitcode"
    exit 1
fi
GIT_WD=/work/p
if [ -e "$GIT_WD/.git" ] && GIT_SHA="$(GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=false GIT_CONFIG_KEY_1=core.hooksPath GIT_CONFIG_VALUE_1=/dev/null GIT_CONFIG_KEY_2=credential.helper GIT_CONFIG_VALUE_2='' git -C "$GIT_WD" rev-parse HEAD 2>/dev/null)" && [ -n "$GIT_SHA" ]; then
    GIT_DIRTY=false
    [ -n "$(GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=false GIT_CONFIG_KEY_1=core.hooksPath GIT_CONFIG_VALUE_1=/dev/null GIT_CONFIG_KEY_2=credential.helper GIT_CONFIG_VALUE_2='' git -C "$GIT_WD" status --porcelain -- . ':(exclude).pypsa-app' 2>/dev/null)" ] && GIT_DIRTY=true
    printf '{"sha": "%s", "dirty": %s}' "$GIT_SHA" "$GIT_DIRTY" > "$CTL/git.json"
fi
PROPOSAL_PY="$(/opt/pixi run --no-install python -c 'import sys; print(sys.executable)')"
{ echo '#!/bin/bash'; printf 'PY=%q\n' "$PROPOSAL_PY"; cat <<'PROPOSAL_EOF'
CTL=/work/p/.pypsa-app/runs/job-1
export PYTHONPATH="$CTL/snapshot${PYTHONPATH:+:$PYTHONPATH}"
if [ ! -e "$CTL/proposal.json" ] && [ ! -e "$CTL/delivered.json" ]; then
    "$PY" -m pypsa_app_snapshot propose --workdir /work/p --tier /tier --control "$CTL" --project proj --run-id job-1 --exclude 'tmp/*' >> "$CTL/stdout.log" 2>&1 || exit 1
fi
PROPOSAL_EOF
} > "$CTL/proposal.sh"
if PYTHONPATH="$ORIG_PYTHONPATH" /opt/pixi run --no-install python -c "import snakemake_storage_plugin_pypsa_app" >/dev/null 2>&1; then
    rm -rf "$CTL/storage-plugin"
else
    export PYTHONPATH="$CTL/storage-plugin${PYTHONPATH:+:$PYTHONPATH}"
fi
if /opt/pixi run --no-install python -c 'import snakemake.api; from snakemake.storage import StorageRegistry; StorageRegistry.cache_storage_provider; import snakemake_storage_plugin_pypsa_app' >> "$CTL/stdout.log" 2>&1; then
    mkdir -p /tier/objects /tier/index /tier/storage/job-1
    export SNAKEMAKE_OUTPUT_CACHE=pypsa-app://
    if [ -f "$CTL/store-token" ]; then
        export SNAKEMAKE_STORAGE_PYPSA_APP_TOKEN="$(cat "$CTL/store-token")"
    fi
    CACHE_ARGS=(--cache --local-storage-prefix /tier/storage/job-1 --storage-pypsa-app-root /tier)
    LOGGER_ARGS+=(--logger-pypsa-app-cache-root /tier/objects)
else
    echo '[pypsa-app] output cache off: the workflow'"'"'s Snakemake cannot bind the cache to a storage plugin' >> "$CTL/stdout.log"
fi
/opt/pixi run --no-install snakemake --unlock --configfile cfg.yaml >> "$CTL/stdout.log" 2>&1 || true
/opt/pixi run --no-install snakemake "${LOGGER_ARGS[@]}" "${CACHE_ARGS[@]}" --configfile cfg.yaml --rerun-incomplete --cores 2 \
    >> "$CTL/stdout.log" 2>&1
SNAKEMAKE_EXIT=$?
rm -rf "$TMPDIR"
rm -rf /tier/storage/job-1
: > "$CTL/propose-attempted"
PYTHONPATH="$CTL/snapshot" /opt/pixi run --no-install python -m pypsa_app_snapshot propose --workdir /work/p --tier /tier --control "$CTL" --project proj --run-id job-1 --exclude 'tmp/*' >> "$CTL/stdout.log" 2>&1 || {
    if [ "$SNAKEMAKE_EXIT" -eq 0 ]; then
        printf '%s\n' 'the workflow finished but its outputs could not be recorded on the cluster (see the run log)' > "$CTL/reason"
        SNAKEMAKE_EXIT=1
    fi
}
kill "$HEARTBEAT_PID" 2>/dev/null || true
echo "$SNAKEMAKE_EXIT" > "$CTL/exitcode"
