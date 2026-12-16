#!/usr/bin/env bash
# Bump every tool pinned in the dotfiles mise.toml to its newest release and
# rewrite the pin, except held tools.
#
# usage: mise-bump [--hold TOOL]...
set -euo pipefail

# postgres: a major version bump needs a data migration, so bump it by hand.
hold=(postgres)
while (($#)); do
  case $1 in
    --hold) hold+=("$2"); shift 2 ;;
    *) echo "usage: mise-bump [--hold TOOL]..." >&2; exit 2 ;;
  esac
done
hold_json="$(printf '%s\n' "${hold[@]}" | jq -R . | jq -s .)"

root="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
cd "$root"

tools=()
while IFS= read -r t; do
  tools+=("$t")
done < <(mise outdated --bump --json | jq -r --arg cfg "$root/mise.toml" --argjson hold "$hold_json" '
  .[] | select(.source.path == $cfg and (.name as $n | $hold | index($n) | not)) | .name')

if ((${#tools[@]} == 0)); then
  echo "nothing to bump"
  exit 0
fi

mise upgrade --bump --yes "${tools[@]}"
