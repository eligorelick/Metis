"""Measure physical app source lines and Python definition quality at worktree or Git revisions."""

from __future__ import annotations

import argparse
import ast
import io
import subprocess
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
APP = "metis_lite"
SUFFIXES = {".py", ".js", ".css", ".html"}
APP_CEILING = 22_950  # Owner decisions of 2026-11-26: ChatGPT provider (650) and analyst additions (300).
MODULE_CEILING = 800


@dataclass
class Module:
    """Keep per-file totals and precise locations for review."""

    lines: int
    functions: int = 0
    over_80: list[str] = field(default_factory=list)
    over_100: list[str] = field(default_factory=list)
    missing_functions: list[str] = field(default_factory=list)
    missing_classes: list[str] = field(default_factory=list)
    missing_module: list[str] = field(default_factory=list)


class Definitions(ast.NodeVisitor):
    """Visit every Python definition, retaining its lexical name."""

    def __init__(self, module: Module) -> None:
        self.module = module
        self.scope: list[str] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if not node.name.startswith("_") and not ast.get_docstring(node):
            self.module.missing_classes.append(self._location(node))
        self._visit_scope(node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.module.functions += 1
        first = min((decorator.lineno for decorator in node.decorator_list), default=node.lineno)
        length = (node.end_lineno or node.lineno) - first + 1
        location = self._location(node)
        record = f"{location} ({length} lines)"
        if length > 80:
            self.module.over_80.append(record)
        if length > 100:
            self.module.over_100.append(record)
        if not node.name.startswith("_") and not ast.get_docstring(node):
            self.module.missing_functions.append(location)
        self._visit_scope(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def _location(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        return f"{node.lineno} {'.'.join([*self.scope, node.name])}"

    def _visit_scope(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()


def git(*args: str) -> bytes:
    """Read repository data without checking out another revision."""
    return subprocess.check_output(["git", *args], cwd=ROOT)


def app_sources(revision: str) -> Iterator[tuple[str, bytes]]:
    """Yield app sources from a checkout, an exported tree, or a Git revision."""
    if revision == "worktree":
        if (ROOT / ".git").exists():
            tracked = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", APP)
            names = set(tracked.decode("utf-8").split("\0")) - {""}
            paths = sorted(ROOT / name for name in names)
        else:
            paths = sorted((ROOT / APP).rglob("*"))
        for path in paths:
            if path.suffix in SUFFIXES and path.is_file():
                yield path.relative_to(ROOT).as_posix(), path.read_bytes()
        return
    archive = git("archive", "--format=tar", revision, APP)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tree:
        for entry in tree:
            if entry.isfile() and PurePosixPath(entry.name).suffix in SUFFIXES:
                source = tree.extractfile(entry)
                assert source is not None
                with source:
                    yield entry.name, source.read()


def measure(name: str, source: bytes) -> Module:
    """Measure one file, counting blank lines and comments as physical lines."""
    item = Module(len(source.splitlines()))
    if name.endswith(".py"):
        tree = ast.parse(source, filename=name)
        if not PurePosixPath(name).name.startswith("_") and not ast.get_docstring(tree):
            item.missing_module.append("module")
        Definitions(item).visit(tree)
    return item


def release_failures(sizes: dict[str, int], additions: int = 0, deletions: int = 0) -> list[str]:
    """Return package, module and change-budget violations under the release contract."""
    failures = [
        f"{name}: {lines:,} lines exceeds {MODULE_CEILING}" for name, lines in sizes.items() if lines > MODULE_CEILING
    ]
    if (total := sum(sizes.values())) > APP_CEILING:
        failures.insert(0, f"App: {total:,} lines exceeds {APP_CEILING:,} by {total - APP_CEILING:,}")
    if deletions < additions:
        failures.append(f"Change adds {additions} app lines and deletes {deletions}; remove at least as many.")
    return failures


def changed_lines(base: str) -> tuple[int, int]:
    """Count added and deleted app source lines against a Git revision, including new files."""
    patterns = [f":(glob){APP}/**/*{suffix}" for suffix in sorted(SUFFIXES)]
    rows = git("diff", "--numstat", "--no-renames", base, "--", *patterns).decode().splitlines()
    additions = sum(int(line.split("\t", 1)[0]) for line in rows)
    deletions = sum(int(line.split("\t", 2)[1]) for line in rows)
    untracked = git("ls-files", "-z", "--others", "--exclude-standard", "--", *patterns)
    additions += sum(len((ROOT / path).read_bytes().splitlines()) for path in untracked.decode().split("\0") if path)
    return additions, deletions


def print_metrics(revision: str, *, details: bool) -> tuple[int, ...]:
    """Print per-module and whole-app counts and optionally list locations."""
    modules = {name: measure(name, source) for name, source in app_sources(revision)}
    if not modules:
        raise RuntimeError(f"{revision}: no app sources found")
    print(f"\n{revision}")
    print(
        f"{'File':46} {'Lines':>6} {'Defs':>5} {'>80':>5} {'>100':>5} {'No fn doc':>9} {'No cls doc':>10} {'No mod doc':>10}"
    )
    columns = ("over_80", "over_100", "missing_functions", "missing_classes", "missing_module")
    rows = []
    for name, module in sorted(modules.items()):
        values = (module.lines, module.functions, *(len(getattr(module, column)) for column in columns))
        rows.append(values)
        print(
            f"{name:46} {values[0]:6} {values[1]:5} {values[2]:5} {values[3]:5} {values[4]:9} {values[5]:10} {values[6]:10}"
        )
    totals = tuple(sum(column) for column in zip(*rows, strict=True))
    print(
        f"{'Total':46} {totals[0]:6} {totals[1]:5} {totals[2]:5} {totals[3]:5} {totals[4]:9} {totals[5]:10} {totals[6]:10}"
    )
    if details:
        for name, module in sorted(modules.items()):
            for column in ("over_80", "missing_functions", "missing_classes", "missing_module"):
                for location in getattr(module, column):
                    print(f"{name}:{location} [{column}]")
    return totals


def main() -> int:
    """Report historical and current counts with an optional worktree gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revisions", nargs="*", help="Git revisions or 'worktree' (default).")
    parser.add_argument("--details", action="store_true", help="Print individual findings and locations.")
    parser.add_argument("--enforce", action="store_true", help="Fail on >100 lines or missing public docstrings.")
    parser.add_argument("--release", action="store_true", help="Enforce the app and per-module release ceilings.")
    parser.add_argument("--change-base", help="Compare additions and deletions with this Git revision.")
    args = parser.parse_args()
    if args.release or args.change_base:
        sizes = {name: len(source.splitlines()) for name, source in app_sources("worktree")}
        changes = changed_lines(args.change_base) if args.change_base else (0, 0)
        failures = release_failures(sizes, *changes)
        print(f"{sum(sizes.values()):,} app lines, {sum(n.endswith('.py') for n in sizes)} Python modules.")
        for failure in failures:
            print(failure)
        if failures or not args.enforce:
            return int(bool(failures))
    current = [print_metrics(revision, details=args.details) for revision in args.revisions or ["worktree"]]
    return int(args.enforce and any(any(row[3:]) for row in current))


if __name__ == "__main__":
    raise SystemExit(main())
