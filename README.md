Hey there!

This is my dotfiles repo. Most of it is a work in progress!

## How it works

Config files live in this repo, not in their usual places. Each top-level folder (`zsh/`, `nvim/`, `git/`, ...) holds one tool's config. [GNU Stow](https://www.gnu.org/software/stow/) symlinks those files to where the tool expects them (`~`, `~/.config/...`). `stow.yaml` maps each folder to its target, and `bin/stow!` (a wrapper in `ts/stow.ts`) runs Stow over it.

So when a tool or I edit `~/.config/nvim/init.lua`, the edit is really to `nvim/init.lua` here. Every config change then shows up in `git diff` and can be committed or reverted like code.

Run `./setup.sh` (or `./setup.sh <section>...` for just some steps). It installs Homebrew packages, `mise` tools and Deno deps, runs each script in `setup/`, then runs `stow!` to create the symlinks.

Scripts live in `sh/`, `py/` and `ts/` and are symlinked into `bin/` without their extension.
