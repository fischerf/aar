#!/usr/bin/env bash
# One-time setup of the aar development VM (WSL Ubuntu 24.04, distro Ubuntu-aar).
# Python venv with aar installed editable from a copy of the checkout
# (~/build/aar, refreshed by scripts/wsl/test.sh), so tests never run on the
# Windows host and never write into the checkout.
#
# Create the VM once (Windows, rootfs from cloud-images.ubuntu.com/wsl):
#   wsl --import Ubuntu-aar E:\WSL\Ubuntu-aar <ubuntu-noble-wsl-amd64-wsl.rootfs.tar.gz> --version 2
# then:
#   wsl -d Ubuntu-aar -u root -- bash /mnt/b/Github_my/aar/scripts/wsl/setup-dev.sh
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
SRC="${AAR_SRC:-/mnt/b/Github_my/aar}"
WORK="$HOME/build/aar"
VENV="$HOME/aar-venv"

echo "==> apt packages"
apt-get update -y
apt-get install -y --no-install-recommends \
  python3 python3-venv python3-dev build-essential git rsync curl ca-certificates zip unzip

echo "==> source copy $SRC -> $WORK"
mkdir -p "$WORK"
bash "$(dirname "$0")/sync.sh" "$SRC"

echo "==> venv $VENV (aar editable, extras all + dev)"
[[ -x "$VENV/bin/python" ]] || python3 -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q -e "$WORK[all,dev]" build
# The tree is lint-clean with ruff 0.15 (pyproject: ruff>=0.15.10); 0.16+ enables many more
# rules by default and reports hundreds of findings, so pin the version the tree was cleaned with.
"$VENV/bin/pip" install -q "ruff==0.15.10"

echo "==> versions"
"$VENV/bin/python" -V
"$VENV/bin/aar" --version 2>/dev/null || "$VENV/bin/python" -c "import agent; print('aar', agent.__version__)"
"$VENV/bin/ruff" --version
