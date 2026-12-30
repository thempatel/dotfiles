#!/usr/bin/env bash

set -e

if [[ -z $DOTFILES_HOME ]]; then
  echo "DOTFILES_HOME unset"
  exit 1
fi

$DOTFILES_HOME/ts/stow.ts "$@"
