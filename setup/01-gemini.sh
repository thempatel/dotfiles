#!/usr/bin/env bash
set -euo pipefail

SRC="${CODE_ROOT:-$HOME/src}/cc-toolshed"
[[ -d "$SRC" ]] || exit 0

TARGET="$HOME/.gemini/config/plugins/cc-toolshed"
mkdir -p "$(dirname "$TARGET")"
ln -sfn "$SRC" "$TARGET"
