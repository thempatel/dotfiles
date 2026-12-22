#!/usr/bin/env -S uv run --no-config --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["typer>=0.9.0", "prompt-toolkit>=3.0"]
# ///
"""wk - pick a project, write a prompt, and start an agent in a fresh worktree.

The worktree is checked out detached at the latest default branch. Worktrees live
in $CODE_ROOT/worktrees/<repo>-wk-N. A worktree is reused when it is free:
registered to the repo, still detached (one on a branch holds someone's work,
e.g. a draft PR waiting for review), no modified tracked files, and either no
Herdr app space open on it or one whose agents are fresh (idle Claude or agy
sessions that haven't been prompted yet, e.g. just after /clear). Worktrees with a fresh space are
preferred, then closed ones, then a new wk-N. The worktree is opened with `hd`,
which gives the prompt to the agent in its agent tab. In the prompt box, enter sends and shift+enter (or ctrl+j) adds a
new line. An empty prompt starts the agent with no message; Esc cancels.

With --prompt, wk skips the prompt box. --background is passed to `hd`. wk
prints `worktree: <path>` before opening it.

With --no-open, wk only prepares the worktree and prints it: no prompt box, no
space. Only worktrees with no space open are reused, since an agent working
there without a space would share it with the space's agent. --branch
checks out a new branch there (reset if it exists), which also keeps the
worktree from being reused while an agent with no space works in it.
"""

import json
import os
import re
import sqlite3
import string
import subprocess
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Annotated

import typer
from prompt_toolkit import prompt
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys

app = typer.Typer(
    add_completion=False,
    rich_markup_mode=None,
    context_settings={"help_option_names": ["-h", "--help"]},
)

CODE_ROOT = Path(os.environ.get("CODE_ROOT", Path.home() / "src"))
WORKTREE_ROOT = CODE_ROOT / "worktrees"
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
CLAUDE_PROJECTS = CLAUDE_DIR / "projects"
# Claude writes <pid>.json here for each running process, with its session id.
CLAUDE_SESSIONS = CLAUDE_DIR / "sessions"
AGY_DIR = Path.home() / ".gemini" / "antigravity-cli"
AGY_CONVERSATIONS = AGY_DIR / "conversations"
# A running agy holds <conversation id>.lock open here for its current conversation.
AGY_PRESENCE = AGY_DIR / "presence"


class Cancelled(Exception):
    """The user backed out of a picker or the prompt box."""


def git(repo: Path | str, *args: str) -> str:
    """Run git in repo and return stdout. Git's stderr passes through; failures raise."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, stdout=subprocess.PIPE, text=True
    ).stdout.strip()


def git_ok(repo: Path | str, *args: str) -> bool:
    """Run git quietly and report whether it succeeded."""
    return (
        subprocess.run(
            ["git", "-C", str(repo), *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )


def git_run(repo: Path | str, *args: str) -> None:
    """Run git with its output going to the terminal; failures raise."""
    subprocess.run(["git", "-C", str(repo), *args], check=True)


def has_remote_branch(repo: Path, ref: str) -> bool:
    return git_ok(repo, "show-ref", "--verify", "--quiet", f"refs/remotes/{ref}")


def resolve_root_repo(path: Path | str) -> Path:
    """Resolve any path inside a repo (including a worktree) to its root repo."""
    first = git(path, "worktree", "list", "--porcelain").splitlines()[0]
    return Path(first.removeprefix("worktree "))


def pick_project() -> Path:
    names = sorted(n for n in os.listdir(CODE_ROOT) if not n.startswith("."))
    selected = fzf(names, "--prompt=project> ", "--height=40%", "--reverse")
    if not selected:
        raise Cancelled
    return CODE_ROOT / selected


def fzf(lines: list[str], *args: str) -> str:
    """Run fzf over lines and return its stdout. Raises Cancelled on esc/ctrl-c."""
    proc = subprocess.run(
        ["fzf", *args], input="\n".join(lines) + "\n", stdout=subprocess.PIPE, text=True
    )
    if proc.returncode not in (0, 1):
        raise Cancelled
    return proc.stdout.rstrip("\n")


def default_branch(repo: Path) -> str:
    try:
        ref = subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ).stdout.strip()
        return ref.removeprefix("refs/remotes/origin/")
    except subprocess.CalledProcessError:
        return git(repo, "rev-parse", "--abbrev-ref", "HEAD")


def default_start_point(repo: Path) -> str:
    """The best start point for a new branch: origin's default branch if it exists."""
    default = default_branch(repo)
    return (
        f"origin/{default}" if has_remote_branch(repo, f"origin/{default}") else default
    )


def refresh_default_branch(repo: Path) -> None:
    """Fetch the default branch so new branches start from the latest commit."""
    default = default_branch(repo)
    if has_remote_branch(repo, f"origin/{default}"):
        git_run(repo, "fetch", "origin", default)


# Herdr's turn count can't tell a /clear from a real prompt, so freshness is read
# from each agent's own session files.
def claude_session_used(session_id: str) -> bool:
    """Whether the Claude session's transcript has an assistant message.

    A session that was never prompted has no transcript yet; one started by
    /clear holds only the /clear command.
    """
    for transcript in CLAUDE_PROJECTS.glob(f"*/{session_id}.jsonl"):
        with transcript.open() as f:
            for line in f:
                try:
                    if json.loads(line).get("type") == "assistant":
                        return True
                except json.JSONDecodeError:
                    continue
    return False


def agy_conversation_used(conversation_id: str) -> bool:
    """Whether the agy conversation has any steps; /clear starts an empty one."""
    db = AGY_CONVERSATIONS / f"{conversation_id}.db"
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            return con.execute("SELECT EXISTS (SELECT 1 FROM steps)").fetchone()[0] == 1
    except sqlite3.Error:
        # Can't tell, so don't hand the worktree to someone else.
        return True


def live_claude_sessions() -> dict[str, list[bool]]:
    """Folder -> whether each Claude process running in it has been used."""
    by_cwd = defaultdict(list)
    for f in CLAUDE_SESSIONS.glob("*.json"):
        try:
            info = json.loads(f.read_text())
            # The file outlives a process that crashed.
            os.kill(info["pid"], 0)
        except (OSError, ValueError, KeyError):
            continue
        by_cwd[info["cwd"]].append(claude_session_used(info["sessionId"]))
    return by_cwd


def live_agy_sessions() -> dict[str, list[bool]]:
    """Folder -> whether each agy process running in it has been used."""
    out = subprocess.run(
        ["lsof", "-c", "agy", "-F", "pfn"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).stdout
    cwds, conversations = {}, defaultdict(list)
    pid = fd = None
    # lsof -F prints one field per line: p<pid>, then f<fd> and n<name> per file.
    for line in out.splitlines():
        kind, value = line[:1], line[1:]
        if kind == "p":
            pid = value
        elif kind == "f":
            fd = value
        elif kind == "n":
            path = Path(value)
            if fd == "cwd":
                cwds[pid] = value
            elif path.parent == AGY_PRESENCE and path.suffix == ".lock":
                conversations[pid].append(path.stem)
    # agy starts a conversation at its first prompt, so a process without one
    # hasn't been used.
    by_cwd = defaultdict(list)
    for pid, cwd in cwds.items():
        by_cwd[cwd].append(any(map(agy_conversation_used, conversations[pid])))
    return by_cwd


def app_workspaces() -> tuple[dict[str, str], set[str]]:
    """The Herdr app's spaces on this computer: (folder -> space id, fresh space ids).

    A space is fresh when its agents are all idle Claude or agy agents, and none
    of the Claude or agy sessions running in its folder has been used.
    """
    spaces = run_json("herdr-app", "ls")
    if not spaces:
        return {}, set()
    sessions = defaultdict(list)
    for live in (live_claude_sessions(), live_agy_sessions()):
        for folder, used in live.items():
            sessions[folder] += used
    open_ws, fresh = {}, set()
    for space in spaces["spaces"]:
        folder = space["folder"]
        if space["machine"] is not None or not folder:
            continue
        open_ws[folder] = space["id"]
        agents = [t for tab in space["tabs"] for t in tab["terminals"] if t["app"]]
        if (
            agents
            and all(
                t["app"] in ("claude-code", "antigravity") and t["status"] == "idle"
                for t in agents
            )
            and sessions[folder]
            and not any(sessions[folder])
        ):
            fresh.add(space["id"])
    return open_ws, fresh


def run_json(*cmd: str) -> dict | None:
    """Run a command and parse its JSON stdout, or None if it fails."""
    proc = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
    )
    try:
        return json.loads(proc.stdout) if proc.returncode == 0 else None
    except json.JSONDecodeError:
        return None


def is_worktree_clean(wt_dir: Path, repo: Path) -> bool:
    """Registered as a worktree of repo, detached, with no modified tracked files."""
    # A directory matching the -wk-N name is not necessarily a worktree of this repo:
    # git status in a plain directory prints nothing, which would read as clean.
    try:
        wt_common = git(
            wt_dir, "rev-parse", "--path-format=absolute", "--git-common-dir"
        )
    except subprocess.CalledProcessError:
        return False
    if wt_common != git(
        repo, "rev-parse", "--path-format=absolute", "--git-common-dir"
    ):
        return False

    # wk leaves worktrees detached; a branch checked out means an agent made it
    # for work in progress, which reuse would switch away from.
    if git_ok(wt_dir, "symbolic-ref", "-q", "HEAD"):
        return False

    status = subprocess.run(
        ["git", "-C", str(wt_dir), "status", "--porcelain", "-uno"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).stdout
    return not status.strip()


def find_worktree_dir(repo: Path, new_agent: bool = False) -> tuple[Path, bool]:
    """A free worktree to reuse, or the next unused wk-N path.

    new_agent: the agent won't run in a space's agent tab, so a worktree with
    a space open is not reused.

    Returns (path, reusable).
    """
    prefix = f"{repo.name}-wk-"
    slots = []
    if WORKTREE_ROOT.is_dir():
        for d in WORKTREE_ROOT.glob(f"{prefix}*"):
            n = d.name.removeprefix(prefix)
            if d.is_dir() and re.fullmatch(r"\d+", n):
                slots.append((int(n), d))
    slots.sort()

    if slots:
        open_ws, fresh = app_workspaces()
        with_fresh = [d for _, d in slots if open_ws.get(str(d)) in fresh]
        closed = [d for _, d in slots if str(d) not in open_ws]
        for d in closed if new_agent else with_fresh + closed:
            if is_worktree_clean(d, repo):
                return d, True

    next_n = slots[-1][0] + 1 if slots else 1
    return WORKTREE_ROOT / f"{prefix}{next_n}", False


# A terminal sends shift+enter as a bare CR, the same as enter, unless the app
# turns on the kitty keyboard protocol's "disambiguate" flag. That flag also
# changes how Esc and ctrl+letter keys are sent, and prompt_toolkit doesn't know
# those sequences, so they are mapped back to the keys they stand for.
KITTY_ON = "\x1b[>1u"
KITTY_OFF = "\x1b[<u"
KITTY_SEQUENCES = {
    "\x1b[13;2u": Keys.ControlJ,  # shift+enter
    "\x1b[27u": Keys.Escape,
    **{f"\x1b[{ord(c)};5u": Keys(f"c-{c}") for c in string.ascii_lowercase},
}


def ask_prompt() -> str:
    """Read the agent's first message from a text box. Raises Cancelled on esc/ctrl-c."""
    ANSI_SEQUENCES.update(KITTY_SEQUENCES)
    bindings = KeyBindings()

    @bindings.add("enter")
    def send(event):
        event.app.exit(result=event.app.current_buffer.text)

    @bindings.add("c-j")
    def newline(event):
        event.current_buffer.newline(copy_margin=False)

    # eager: fire on Esc alone instead of waiting to see if it starts an
    # alt+key sequence.
    @bindings.add("escape", eager=True)
    def cancel(event):
        event.app.exit(exception=Cancelled())

    print("Prompt for the agent. enter: send, shift+enter: new line, esc: cancel.")
    print("An empty prompt starts the agent with no message.\n")
    sys.stdout.write(KITTY_ON)
    sys.stdout.flush()
    try:
        text = prompt(
            "> ",
            multiline=True,
            prompt_continuation="  ",
            key_bindings=bindings,
        )
    except KeyboardInterrupt:
        raise Cancelled
    finally:
        sys.stdout.write(KITTY_OFF)
        sys.stdout.flush()
    return text.strip()


def ensure_detached_worktree(repo: Path, new_agent: bool = False) -> Path:
    """A worktree with a detached checkout of the latest default branch."""
    WORKTREE_ROOT.mkdir(parents=True, exist_ok=True)
    refresh_default_branch(repo)
    base = default_start_point(repo)

    wt_dir, reusable = find_worktree_dir(repo, new_agent)
    if reusable:
        git_run(wt_dir, "switch", "--detach", base)
    else:
        git_run(repo, "worktree", "add", "--detach", str(wt_dir), base)
    return wt_dir


@app.command(help=__doc__)
def main(
    repo_path: Annotated[
        str | None, typer.Argument(help="Repo to use; skips the project picker.")
    ] = None,
    free: Annotated[
        bool,
        typer.Option(
            "--free", help="Print the worktree wk would reuse, or None (exit 1)."
        ),
    ] = False,
    prompt: Annotated[
        str | None,
        typer.Option(
            "--prompt", "-p", help="Message for the agent; skips the prompt box."
        ),
    ] = None,
    background: Annotated[
        bool,
        typer.Option(
            "--background", help="Open the space without showing it (passed to hd)."
        ),
    ] = False,
    no_open: Annotated[
        bool,
        typer.Option(
            "--no-open", help="Prepare the worktree and print it; open no space."
        ),
    ] = False,
    branch: Annotated[
        str | None,
        typer.Option("--branch", help="Check out this new branch in the worktree."),
    ] = None,
) -> None:
    if free and not repo_path:
        sys.exit("Error: --free requires <repo-path>")

    try:
        repo_arg = repo_path or str(pick_project())
    except Cancelled:
        return

    if not git_ok(repo_arg, "rev-parse", "--git-dir"):
        sys.exit(f"Error: {repo_arg} is not a git repository")
    repo = resolve_root_repo(repo_arg)

    # --free is a query: no prune, no fetch, no worktree created.
    if free:
        wt_dir, reusable = find_worktree_dir(repo, no_open)
        print(wt_dir if reusable else "None")
        raise typer.Exit(0 if reusable else 1)

    if prompt is None and not no_open:
        try:
            prompt = ask_prompt()
        except Cancelled:
            return

    git_run(repo, "worktree", "prune")
    wt_dir = ensure_detached_worktree(repo, no_open)

    if branch:
        git_run(wt_dir, "switch", "-C", branch)

    envrc = wt_dir / ".envrc"
    if envrc.is_file():
        subprocess.run(["direnv", "allow", str(envrc)], check=True)

    if no_open:
        print(f"worktree: {wt_dir}", flush=True)
        return

    hd_args = ["hd", str(wt_dir)]
    if prompt:
        hd_args += ["--prompt", prompt]
    if background:
        hd_args.append("--background")
    print(f"worktree: {wt_dir}", flush=True)
    os.execvp("hd", hd_args)


if __name__ == "__main__":
    try:
        app()
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode or 1)
