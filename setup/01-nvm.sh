#!/usr/bin/env bash

set -e

export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"

if [[ -s $NVM_DIR/nvm.sh ]]; then
  echo "nvm installed"
else
  PROFILE=/dev/null bash -c \
    'curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash'
fi

# nvm.sh returns non-zero from internal checks, which `set -e` would exit on.
set +e
source "$NVM_DIR/nvm.sh"
set -e
# The Node in the dotfiles .nvmrc, which dev-node runs and later setup uses.
nvm install "$(cat "$(dirname "$0")/../.nvmrc")"
