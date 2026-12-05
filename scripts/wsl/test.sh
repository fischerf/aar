#!/usr/bin/env bash
# Run the aar test suite (and ruff) in the WSL dev VM on a fresh copy of a checkout.
#   wsl -d Ubuntu-aar -u root -- bash /mnt/b/Github_my/aar/scripts/wsl/test.sh [src] [pytest args]
# src defaults to /mnt/b/Github_my/aar; pass a worktree (/mnt/b/Github_my/aar_wt/<name>) to test it.
# tests/test_wsl_sandbox.py is skipped: it calls wsl.exe, which can take the VM down.
set -uo pipefail
SRC="${1:-/mnt/b/Github_my/aar}"
shift || true
WORK="${AAR_WORK:-$HOME/build/aar}"
VENV="$HOME/aar-venv"
LOG="$HOME/aar-pytest.log"

bash "$(dirname "$0")/sync.sh" "$SRC"
cd "$WORK"
"$VENV/bin/python" -m pytest -q --ignore=tests/test_wsl_sandbox.py -p no:cacheprovider "$@" > "$LOG" 2>&1
code=$?
tail -5 "$LOG"
echo "==> ruff (agent, tests)"
"$VENV/bin/ruff" check agent tests || code=1
"$VENV/bin/ruff" format --check agent tests || code=1
echo "exit=$code (full log: $LOG)"
exit $code
