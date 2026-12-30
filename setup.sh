#!/usr/bin/env bash
# Usage: ./setup.sh [section...]
# Sections: brew mise pre-commit setup npm stow. No args runs all of them in that order.

set -e
export PATH="$HOME/.local/bin:$PATH"

THIS_DIR="$(realpath $(dirname "$0"))"
export DOTFILES_HOME="$THIS_DIR"
export MISE_GLOBAL_CONFIG_ROOT="$DOTFILES_HOME"
export MISE_GLOBAL_CONFIG_FILE="$MISE_GLOBAL_CONFIG_ROOT/mise.toml"
export MISE_TRUSTED_CONFIG_PATHS="$MISE_GLOBAL_CONFIG_FILE"

SECTIONS=(brew mise pre-commit setup npm stow)

for section in "$@"; do
  if [[ " ${SECTIONS[*]} " != *" $section "* ]]; then
    echo "unknown section: $section (expected one of: ${SECTIONS[*]})" >&2
    exit 1
  fi
done

cd "$DOTFILES_HOME"

if ! which brew > /dev/null; then
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

  if [[ -d /opt/homebrew/bin/ ]]; then
    prefix=/opt/homebrew
  elif [[ -d /usr/local/Homebrew ]]; then
    prefix=/usr/local
  fi

  profile_str="$prefix/bin/brew shellenv"
  echo "eval \"\$($profile_str)\"" >> $HOME/.zprofile

  output=$($profile_str)
  eval "$output"
fi

if ! command -v mise &> /dev/null; then
  curl https://mise.run | MISE_VERSION=v2026.3.12 sh
fi
eval "$(mise activate bash)"

run_brew() {
  ./brew/install.sh
}

run_mise() {
  mise i
}

run_npm() {
  export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  # nvm.sh returns non-zero from internal checks, which `set -e` would exit on.
  set +e
  source "$NVM_DIR/nvm.sh"
  set -e
  # Installs and switches to the Node in .nvmrc, which dev-node runs.
  nvm install
  npm install
}

run_pre-commit() {
  pre-commit install
}

run_setup() {
  for setup in setup/*; do
    echo "> $setup"
    $setup
  done
}

run_stow() {
  $DOTFILES_HOME/bin/stow! -yc ./stow.yaml
}

if [[ $# -eq 0 ]]; then
  set -- "${SECTIONS[@]}"
fi

for section in "$@"; do
  "run_$section"
done
