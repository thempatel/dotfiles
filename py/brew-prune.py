#!/usr/bin/env -S uv run --no-config --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["typer>=0.9.0"]
# ///
"""brew-prune - Pick Homebrew packages to uninstall, least recently used first.

Last use is the newest of:
  typed      a command from the package appears in atuin history
  used       anything ran its executables or loaded its libraries (access time)
  opened     the app was opened (Spotlight's last-used date)
  running    one of its processes is alive right now
  installed  no use seen since it was installed or last upgraded

Upgrading replaces those files, which loses their access times, so
"installed" means "unknown before this date", not "never used".

Only top-level packages are listed. The indented line under one names the
dependencies nothing else needs: brew removes them along with it, and the size
shown includes them.
"""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path

import typer

DAY = 86400
# Installing touches the files too, so an access this close to the
# install time is not evidence of use.
INSTALL_SLACK = 3600

BREWFILES = Path(__file__).resolve().parent.parent / "brew"
ATUIN_DB = Path(
    os.environ.get("ATUIN_DB_PATH", "~/.local/share/atuin/history.db")
).expanduser()
MISE_SHIMS = Path("~/.local/share/mise/shims").expanduser()

# Start of a line, or after a pipe, separator, subshell or backtick.
COMMAND_START = re.compile(r"(?:^|[|;&(`\n])\s*")
# VAR=value assignments and wrappers that come before the real command.
PREFIX = re.compile(r"(?:\w+=\S*|sudo|env|time|command|exec|nohup|xargs)\s+")
WORD = re.compile(r"[^\s|;&()`<>]+")


@dataclass
class Package:
    name: str
    kind: str  # "brew" or "cask", as spelled in a Brewfile
    installed: float
    roots: list[Path]
    bins: list[Path] = field(default_factory=list)
    libs: list[Path] = field(default_factory=list)
    apps: list[Path] = field(default_factory=list)
    deps: list[str] = field(default_factory=list)  # needed by nothing else
    size_kb: int = 0
    last: float = 0
    source: str = ""
    notes: list[str] = field(default_factory=list)

    def saw(self, when: float, source: str) -> None:
        if when > self.last:
            self.last, self.source = when, source

    @cached_property
    def real_roots(self) -> list[Path]:
        return [r.resolve() for r in self.roots]

    def owns(self, path: Path) -> bool:
        real = path.resolve()
        return any(real.is_relative_to(r) for r in self.real_roots)


def output(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


def spin(title: str, *cmd: str, check: bool = True) -> str:
    """Like output(), with a spinner on stderr while the command runs."""
    tty = sys.stderr.isatty()
    if tty:
        cmd = ("gum", "spin", "--show-stdout", f"--title={title}", "--", *cmd)
    try:
        done = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, check=False)
    finally:
        if tty:
            # On Ctrl-C gum leaves its line behind and the cursor hidden.
            sys.stderr.write("\r\033[K\033[?25h")
            sys.stderr.flush()
    if done.returncode == 130:
        raise typer.Exit(130)
    if check:
        done.check_returncode()
    return done.stdout


def exclusive_deps(formulae: list[dict]) -> dict[str, list[str]]:
    """For each formula, the dependencies brew would autoremove with it."""
    names = {}
    for f in formulae:
        for alias in (f["name"], f["full_name"], *f["aliases"], *f["oldnames"]):
            names[alias] = f["full_name"]

    needs, requested = {}, set()
    for f in formulae:
        keg = f["installed"][-1]
        deps = [d["full_name"] for d in keg.get("runtime_dependencies") or []]
        needs[f["full_name"]] = {names[d] for d in deps if d in names}
        if keg.get("installed_on_request"):
            requested.add(f["full_name"])

    # runtime_dependencies is already recursive, so one level is enough.
    return {
        name: sorted(
            deps - requested - set().union(*(needs[r] for r in requested - {name}))
        )
        for name, deps in needs.items()
    }


def load_packages(prefix: Path) -> list[Package]:
    # Only leaves: anything else is needed by another package.
    with ThreadPoolExecutor() as pool:
        listing = pool.submit(output, "brew", "leaves")
        info = json.loads(
            spin(
                "Reading installed packages…",
                "brew",
                "info",
                "--json=v2",
                "--installed",
            )
        )
        leaves = set(listing.result().split())
    deps = exclusive_deps(info["formulae"])
    packages = []

    for f in info["formulae"]:
        if f["full_name"] not in leaves:
            continue
        keg = prefix / "opt" / f["name"]
        p = Package(
            name=f["full_name"],
            kind="brew",
            installed=max((i.get("time") or 0 for i in f["installed"]), default=0),
            roots=[prefix / "Cellar" / f["name"]],
            deps=deps[f["full_name"]],
        )
        if not f["installed"][-1].get("installed_on_request"):
            p.notes.append("leftover dependency")
        for sub in ("bin", "sbin"):
            if (keg / sub).is_dir():
                p.bins += [b for b in (keg / sub).iterdir() if p.owns(b)]
        for root, _, files in os.walk(keg / "lib"):
            p.libs += [Path(root, n) for n in files if n.endswith((".dylib", ".so"))]
        packages.append(p)

    for c in info["casks"]:
        p = Package(
            name=c["full_token"],
            kind="cask",
            installed=c.get("installed_time") or 0,
            roots=[prefix / "Caskroom" / c["token"]],
        )
        links = []
        for artifact in c["artifacts"]:
            for app in artifact.get("app") or []:
                if isinstance(app, str):
                    p.apps.append(Path("/Applications") / Path(app).name)
            if binary := artifact.get("binary"):
                target = binary[0]
                if len(binary) > 1 and isinstance(binary[1], dict):
                    target = binary[1].get("target", target)
                target = Path(target)
                in_app = ".app" in str(target)
                links.append(
                    target
                    if target.is_absolute() and not in_app
                    else prefix / "bin" / target.name
                )
        p.roots += p.apps
        # Docker Desktop and OrbStack both link `docker`; only the one that
        # the link points into gets the credit.
        p.bins = [b for b in links if b.exists() and p.owns(b)]
        packages.append(p)

    return packages


def command_names(line: str):
    for start in COMMAND_START.finditer(line):
        pos = start.end()
        while prefix := PREFIX.match(line, pos):
            pos = prefix.end()
        if word := WORD.match(line, pos):
            yield word.group().rsplit("/", 1)[-1]


def atuin_last_used() -> dict[str, float]:
    if not ATUIN_DB.exists():
        typer.echo(
            f"No atuin history at {ATUIN_DB}; using access times only.", err=True
        )
        return {}
    db = sqlite3.connect(f"file:{ATUIN_DB}?mode=ro", uri=True)
    last: dict[str, float] = {}
    rows = db.execute(
        "select command, max(timestamp) from history"
        " where deleted_at is null group by command"
    )
    for command, stamp in rows:
        for name in command_names(command):
            last[name] = max(last.get(name, 0), stamp / 1e9)
    return last


def app_last_opened(app: Path) -> float:
    raw = subprocess.run(
        ["mdls", "-raw", "-name", "kMDItemLastUsedDate", str(app)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    try:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S %z").timestamp()
    except ValueError:  # "(null)" when it was never opened
        return 0


def measurable(p: Package) -> bool:
    return bool(p.bins or p.libs or p.apps)


def measure(packages: list[Package]) -> None:
    typed = atuin_last_used()
    # Every folder that has a running process somewhere under it.
    running = {
        folder
        for path in set(output("ps", "-axo", "comm=").splitlines())
        if path.startswith("/")
        for folder in Path(path).resolve().parents
    }
    brewfile = brewfile_entries()

    for p in packages:
        p.saw(p.installed, "installed")
        for b in p.bins:
            p.saw(typed.get(b.name, 0), "typed")
        for f in p.bins + p.libs:
            if (
                f.exists()
                and (atime := f.stat().st_atime) > p.installed + INSTALL_SLACK
            ):
                p.saw(atime, "used")
        for app in p.apps:
            p.saw(app_last_opened(app), "opened")
        if not running.isdisjoint(p.real_roots):
            p.saw(time.time(), "running")

        if (p.kind, p.name) in brewfile:
            p.notes.append("in Brewfile")
        if not measurable(p):
            p.notes.append("use can't be seen")
        if p.apps and not any(app.exists() for app in p.apps):
            p.notes.append("app already deleted")
        short = p.name.rsplit("/", 1)[-1].split("@")[0]
        if any(b.name == short and (MISE_SHIMS / b.name).exists() for b in p.bins):
            p.notes.append("mise has it too")

    roots = {str(r): p for p in packages for r in p.roots if r.exists()}
    cellar = Path(output("brew", "--cellar").strip())
    for p in packages:
        for dep in p.deps:
            roots[str(cellar / dep.rsplit("/", 1)[-1])] = p
    # du exits non-zero if it can't read some file; the totals are still usable.
    sizes = spin("Measuring sizes…", "du", "-sk", *roots, check=False)
    for line in sizes.splitlines():
        kb, root = line.split("\t", 1)
        roots[root].size_kb += int(kb)


def brewfile_entries() -> set[tuple[str, str]]:
    entry = re.compile(r'^\s*(brew|cask)\s+"([^"]+)"', re.MULTILINE)
    return {
        m.groups()
        for f in BREWFILES.glob("Brewfile*")
        for m in entry.finditer(f.read_text())
    }


def remove_from_brewfiles(gone: list[Package]) -> None:
    for f in sorted(BREWFILES.glob("Brewfile*")):
        old = f.read_text()
        new = old
        for p in gone:
            new = re.sub(
                rf'^\s*{p.kind}\s+"{re.escape(p.name)}".*\n?',
                "",
                new,
                flags=re.MULTILINE,
            )
        if new != old:
            f.write_text(new)
            typer.echo(f"Removed from {f}")


def is_proposed(p: Package, days: int) -> bool:
    idle = time.time() - p.last > days * DAY
    return idle and measurable(p) and "in Brewfile" not in p.notes


def human_size(kb: int) -> str:
    return f"{kb / 1024**2:.1f} GB" if kb >= 1024**2 else f"{kb / 1024:.0f} MB"


def label(p: Package, width: int) -> str:
    # No commas: gum splits --selected on them.
    date = datetime.fromtimestamp(p.last).strftime("%Y-%m-%d") if p.last else "unknown"
    row = f"{p.name:<{width}}  {date:<10}  {p.source:<9}  {human_size(p.size_kb):>7}"
    notes = (["cask"] if p.kind == "cask" else []) + p.notes
    row = f"{row}  {' · '.join(notes)}".rstrip()
    if p.deps:
        # Leave room for gum's cursor and tick, so the line never wraps.
        room = max(shutil.get_terminal_size().columns - 6, 20)
        line = f"    └ {' '.join(p.deps)}"
        row += "\n" + (line if len(line) <= room else line[: room - 1] + "…")
    return row


def page_size(rows: list[str], lines: int) -> int:
    """Most items per gum page such that every page fits in this many lines."""
    heights = [row.count("\n") + 1 for row in rows]
    for size in range(len(rows), 1, -1):
        pages = range(0, len(rows), size)
        if all(sum(heights[i : i + size]) <= lines for i in pages):
            return size
    return 1


def main(
    days: int = typer.Option(
        90, "--days", "-d", min=0, help="Preselect packages unused this long."
    ),
    list_only: bool = typer.Option(
        False, "--list", "-l", help="Print the ranking and exit."
    ),
) -> None:
    prefix = Path(output("brew", "--prefix").strip())
    packages = load_packages(prefix)
    measure(packages)
    packages.sort(key=lambda p: p.last)

    width = max((len(p.name) for p in packages), default=0)
    rows = {label(p, width): p for p in packages}
    proposed = [row for row, p in rows.items() if is_proposed(p, days)]

    if list_only:
        for row in rows:
            typer.echo(f"{'✓' if row in proposed else ' '} {row}")
        return
    if not rows:
        typer.echo("Nothing to remove.")
        return

    height = page_size(list(rows), shutil.get_terminal_size().lines - 6)
    picked = subprocess.run(
        [
            "gum", "choose", "--no-limit", f"--height={height}",
            f"--header=Uninstall which? Least recently used first; ✓ = unused for {days}+ days",
            f"--selected={','.join(proposed)}",
            # Items can span two lines, so separate them with a blank one.
            "--input-delimiter=\n\n", "--output-delimiter=\n\n",
        ],
        input="\n\n".join(rows),
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )  # fmt: skip
    chosen = [
        rows[line] for line in picked.stdout.rstrip("\n").split("\n\n") if line in rows
    ]
    if picked.returncode or not chosen:
        typer.echo("Nothing removed.")
        return

    # Formulae and casks can share a name, so say which is meant. Casks go one
    # at a time so that one with a broken uninstaller doesn't block the rest.
    # If the app was deleted by hand its uninstall script went with it, and brew
    # only skips a missing script with --force.
    batches = [
        (["--cask"] + ["--force"] * ("app already deleted" in p.notes), [p.name])
        for p in chosen
        if p.kind == "cask"
    ]
    if formulae := [p.name for p in chosen if p.kind == "brew"]:
        batches.insert(0, (["--formula"], formulae))
    for flags, names in batches:
        preview = spin(
            "Checking what brew would remove…",
            "brew", "uninstall", "--dry-run", *flags, *names,
        )  # fmt: skip
        # Drop the list of every file; keep the packages and orphaned dependencies.
        typer.echo("\n".join(x for x in preview.splitlines() if x and x[0] != "/"))

    size = human_size(sum(p.size_kb for p in chosen))
    question = f"Uninstall {len(chosen)} package(s), about {size}?"
    if any("in Brewfile" in p.notes for p in chosen):
        question += " Their Brewfile entries go too."
    if subprocess.run(
        ["gum", "confirm", "--default=false", question], check=False
    ).returncode:
        typer.echo("Nothing removed.")
        return

    failed = False
    for flags, names in batches:
        failed |= (
            subprocess.run(
                ["brew", "uninstall", *flags, *names], check=False
            ).returncode
            != 0
        )
    remove_from_brewfiles([p for p in chosen if not p.roots[0].exists()])
    if failed:
        raise typer.Exit(1)


if __name__ == "__main__":
    typer.run(main)
