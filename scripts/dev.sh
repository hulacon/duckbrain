#!/bin/bash
# dev.sh — the GUI on a made-up project, reloading as the code is edited.
#
#   bash scripts/dev.sh                 # the "ready" scenario
#   bash scripts/dev.sh new-user        # another one; --list names them all
#   bash scripts/dev.sh ready --keep    # keep what the last session changed
#
# For working on how the GUI looks and reads. It needs no Slurm job and no real
# data: scripts/dev_demo.py builds the project, and squeue, sbatch and the
# container runtime are stubs, so nothing can be submitted. One small process,
# light enough for a login node. It stops by itself after DUCKBRAIN_DEV_HOURS
# (default 8).
#
# The port and the link stay the same from one run to the next, so one SSH
# tunnel and one browser tab last the day. A save is noticed when it is made on
# this machine and while a browser tab is open. After editing with no tab open,
# start this again, or the page may mix new code with old.

set -euo pipefail
umask 077

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${DUCKBRAIN_DEV_DIR:-/tmp/duckbrain-dev-$(id -un)}"
PORT="${DUCKBRAIN_PORT:-$((10000 + $(id -u) % 20000))}"
SCENARIO=ready
KEEP=()
LIST=
for arg in "$@"; do
    case "$arg" in
        --list) LIST=1 ;;
        --keep) KEEP=(--keep) ;;
        *) SCENARIO="$arg" ;;
    esac
done

# The environment launch.sh would use. A worktree has no .conda-prefix of its
# own (git ignores it), so the main checkout's is read as well.
MAIN="$(dirname "$(git -C "$REPO" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)")"
PREFIX="${DUCKBRAIN_CONDA_PREFIX:-$(cat "$REPO/.conda-prefix" 2>/dev/null || cat "$MAIN/.conda-prefix" 2>/dev/null || true)}"
for bin in ${PREFIX:+"$PREFIX/bin"} "$REPO/.venv/bin"; do
    if [ -x "$bin/streamlit" ]; then
        export PATH="$bin:$PATH"
        break
    fi
done
export PYTHONPATH="$REPO/src" PYTHONNOUSERSITE=1

if [ -n "$LIST" ]; then
    exec python "$REPO/scripts/dev_demo.py" list
fi

python "$REPO/scripts/dev_demo.py" build "$ROOT" "$SCENARIO" ${KEEP[@]+"${KEEP[@]}"}
exports="$(python "$REPO/scripts/dev_demo.py" env "$ROOT" "$SCENARIO")"
eval "$exports"
export PATH="$ROOT/bin:$PATH"

# The same gate as launch.sh. The token is kept, readable by its owner only, so
# the link survives a restart.
[ -s "$ROOT/token" ] || python -c 'import secrets; print(secrets.token_urlsafe(24))' > "$ROOT/token"
DUCKBRAIN_ACCESS_TOKEN="$(cat "$ROOT/token")"
export DUCKBRAIN_ACCESS_TOKEN

# A login node is reached directly; a compute node only through one.
JUMP="-J $(id -un)@login.talapas.uoregon.edu "
[[ "$(hostname)" == login* ]] && JUMP=

echo "duckbrain dev: scenario '$SCENARIO', code from $REPO"
echo "  Once, from your own computer:"
echo "    ssh -N -o ServerAliveInterval=30 -L ${PORT}:localhost:${PORT} ${JUMP}$(id -un)@$(hostname)"
echo "  Then open (it is your key to this session; don't share it):"
echo "    http://localhost:${PORT}/?token=${DUCKBRAIN_ACCESS_TOKEN}"

# Streamlit ignores saves to any module under a hidden directory, and worktrees
# are often kept in one (.worktrees/): the page would rerun with the old module.
# The rule has no setting, so it is taken out here. `remove` fails loudly if a
# later Streamlit changes it.
STREAMLIT='from streamlit.watcher.folder_black_list import DEFAULT_FOLDER_BLACKLIST as ignored
ignored.remove("**/.*")
from streamlit.web.cli import main
main(prog_name="streamlit")'

exec timeout "${DUCKBRAIN_DEV_HOURS:-8}h" python -c "$STREAMLIT" run "$REPO/src/duckbrain/gui/serve.py" \
    --server.port "$PORT" \
    --server.address 127.0.0.1 \
    --server.headless true \
    --server.runOnSave true \
    --browser.gatherUsageStats false
