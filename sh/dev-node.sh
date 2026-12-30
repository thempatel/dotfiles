#!/usr/bin/env bash
# Run a dotfiles TypeScript script on the nvm-installed Node that the dotfiles
# .nvmrc names, whatever `node` is on PATH. Work repos put proto's shims first,
# and the Node they pin may be older than 22.18, which can't run .ts files.

nvmrc="$(cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/.." && pwd)/.nvmrc"
want=$(tr -d '[:space:]' < "$nvmrc")
want=${want#v}

# A partial version like 25 matches the newest installed 25.x.y.
nvm_node="${NVM_DIR:-$HOME/.nvm}/versions/node"
match=$(ls -d "$nvm_node/v$want" "$nvm_node/v$want".* 2> /dev/null | sort -V | tail -1)
if [[ -z "$match" ]]; then
  echo "dev-node: Node $want from $nvmrc isn't installed; run: nvm install $want" >&2
  exit 1
fi

exec "$match/bin/node" "$@"
