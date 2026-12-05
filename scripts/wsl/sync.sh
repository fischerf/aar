#!/usr/bin/env bash
# Copy a checkout (default /mnt/b/Github_my/aar, or a worktree) to ~/build/aar,
# where the VM's venv has aar installed editable. Files the checkout ignores
# (.gitignore: sessions, dist, local tools, the extensions registry) and the
# user's untracked config.json stay out.
#   bash scripts/wsl/sync.sh [/mnt/b/Github_my/aar_wt/<name>]
set -euo pipefail
SRC="${1:-${AAR_SRC:-/mnt/b/Github_my/aar}}"
WORK="${AAR_WORK:-$HOME/build/aar}"
mkdir -p "$WORK"
rsync -a --delete --delete-excluded --filter=':- .gitignore' \
  --exclude .git --exclude .venv --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache \
  --exclude .agent --exclude aar-extensions-registry --exclude /dist --exclude /build \
  --exclude /config.json --exclude '/*.bat' --exclude node_modules --exclude '*.egg-info' \
  "$SRC/" "$WORK/"
echo "synced $SRC -> $WORK"
