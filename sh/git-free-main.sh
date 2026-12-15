#!/usr/bin/env bash
# Detach the worktree that has main checked out, leaving it on the same
# commit, so main can be checked out here. Does nothing if main is checked out
# in this worktree or in the repo's root worktree.
#
# Usage: git free-main [branch]   (default: main)

set -euo pipefail

branch="${1:-main}"
here=$(cd "$(git rev-parse --show-toplevel)" && pwd -P)

# The first entry of `git worktree list` is always the root worktree.
root=""
holder=""
wt=""
while IFS= read -r line; do
  case "$line" in
    "worktree "*)
      wt="${line#worktree }"
      if [ -z "$root" ]; then root="$wt"; fi
      ;;
    "branch refs/heads/$branch") holder="$wt" ;;
  esac
done < <(git worktree list --porcelain)

if [ -z "$holder" ]; then
  echo "$branch isn't checked out anywhere"
  exit 0
fi

holder=$(cd "$holder" && pwd -P)
root=$(cd "$root" && pwd -P)
if [ "$holder" = "$here" ] || [ "$holder" = "$root" ]; then
  echo "$branch is checked out in $holder; leaving it"
  exit 0
fi

git -C "$holder" switch --detach --quiet
echo "detached $holder at $(git -C "$holder" rev-parse --short HEAD); $branch is free"
