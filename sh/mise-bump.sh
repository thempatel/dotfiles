#!/usr/bin/env bash
# Bump every tool pinned in the dotfiles mise.toml to its newest release and
# rewrite the pin, except the held tools below.
set -euo pipefail

# postgres: a major version bump needs a data migration, so bump it by hand.
hold='["deno", "direnv", "postgres"]'

root="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
cd "$root"

tools=()
while IFS= read -r t; do
  tools+=("$t")
done < <(mise outdated --bump --json | jq -r --arg cfg "$root/mise.toml" --argjson hold "$hold" '
  .[] | select(.source.path == $cfg and (.name as $n | $hold | index($n) | not)) | .name')

if ((${#tools[@]} == 0)); then
  echo "nothing to bump"
  exit 0
fi

mise upgrade --bump --yes "${tools[@]}"
