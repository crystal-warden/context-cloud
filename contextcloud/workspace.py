"""What of a workspace the index reads: the Python files under its root that are the code's own, and nothing else.

The index reads only paths under the root, as they are: a symbolic link is never followed (a link inside the
workspace can point anywhere, and what it points to is not the workspace's code), nor is a path that leaves the root
(`../x`, an absolute path). It does not read what is not the code's own: a virtual environment (`.venv`), caches
(`__pycache__`), build output (`target`), installed packages (`node_modules`), any hidden folder, and whatever a
`.gitignore` in the workspace ignores. A file larger than `MAX_FILE_BYTES` is generated or data, not code anyone
wrote, and is skipped with a note, so one such file cannot stall the index.

The `.gitignore` rules are the common ones, read with the standard library: blank lines and `#` comments, `!` to
re-include, a trailing `/` for folders only, a pattern with a `/` anchored to its file's folder and one without
matched at any depth, `*`, `?`, `[...]` and `**` (`**/x`, `x/**`, `a/**/b`). As in git, the last matching rule wins,
a `.gitignore` in a folder applies below that folder, and nothing inside an ignored folder can be re-included.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

MAX_FILE_BYTES = 512 * 1024
IGNORED_DIRS = {"__pycache__", "target", "node_modules", "venv", "site-packages"}


class Refused(ValueError):
    """A path the index does not read, and why."""


def _is_link(path: Path) -> bool:
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except OSError:
        return False


def confined(root: Path, rel: str) -> Path:
    """The file `rel` names under `root`, or Refused when it leaves the root or passes through a symbolic link."""
    root = Path(root).resolve()
    rel_path = Path(rel)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise Refused(f"{rel} is outside the workspace")
    path = root
    for part in rel_path.parts:
        path = path / part
        if _is_link(path):
            raise Refused(f"{rel} is a link, which the map does not follow")
    if root not in path.resolve().parents and path.resolve() != root:
        raise Refused(f"{rel} is outside the workspace")
    return path


def read(root: Path, rel: str, max_bytes: Optional[int] = MAX_FILE_BYTES) -> str:
    """The text of a workspace file, read only when it is confined to the root and within the size cap (None: no cap)."""
    path = confined(root, rel)
    size = os.lstat(path).st_size
    if max_bytes is not None and size > max_bytes:
        raise Refused(f"{rel} is {size // 1024} KB, larger than the map reads ({max_bytes // 1024} KB)")
    return path.read_text(encoding="utf-8", errors="replace")


# -- .gitignore
def _translate(pattern: str) -> str:
    """One gitignore glob as a regular expression over a slash separated path."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out += "/.*"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        elif pattern[i] == "[":
            end = pattern.find("]", i + 2 if pattern[i + 1:i + 2] in ("!", "^") else i + 1)
            if end == -1:
                out += re.escape("[")
                i += 1
            else:
                body = pattern[i + 1:end]
                if body[:1] in ("!", "^"):
                    body = "^" + body[1:]
                out += "[" + body.replace("\\", "\\\\") + "]"
                i = end + 1
        elif pattern[i] == "\\" and i + 1 < len(pattern):
            out += re.escape(pattern[i + 1])
            i += 2
        else:
            out += re.escape(pattern[i])
            i += 1
    return out


class Rule:
    def __init__(self, base: str, line: str) -> None:
        self.negate = line.startswith("!")
        if self.negate:
            line = line[1:]
        elif line.startswith("\\!") or line.startswith("\\#"):
            line = line[1:]
        self.dir_only = line.endswith("/")
        line = line.rstrip("/")
        anchored = "/" in line
        line = line.lstrip("/")
        body = _translate(line)
        prefix = "" if anchored else "(?:.*/)?"
        self.base = base
        self.regex = re.compile(prefix + body + r"\Z", re.DOTALL)

    def matches(self, rel: str, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        if self.base:
            if not rel.startswith(self.base + "/"):
                return False
            rel = rel[len(self.base) + 1:]
        return bool(self.regex.match(rel))


def parse_gitignore(text: str, base: str = "") -> List[Rule]:
    rules = []
    for raw in text.splitlines():
        line = raw.rstrip("\n")
        # trailing spaces are dropped unless escaped
        while line.endswith(" ") and not line.endswith("\\ "):
            line = line[:-1]
        if line.endswith("\\ "):
            line = line[:-2] + " "
        if not line or line.startswith("#"):
            continue
        rules.append(Rule(base, line))
    return rules


def ignored(rules: List[Rule], rel: str, is_dir: bool) -> bool:
    verdict = False
    for rule in rules:
        if rule.matches(rel, is_dir):
            verdict = not rule.negate
    return verdict


# -- the walk
def python_files(root: Path, skip_dir: Optional[Callable[[str], bool]] = None,
                 skip_file: Optional[Callable[[str], bool]] = None,
                 max_bytes: Optional[int] = MAX_FILE_BYTES) -> Tuple[List[str], List[Dict[str, str]]]:
    """The workspace's Python files, as slash separated paths from the root, and the ones skipped with a reason (a
    link, a file over the size cap). Ignored folders and files are left out without a note: they are not the code's.
    `skip_dir` and `skip_file` let a caller leave out more, by path from the root."""
    return _walk(root, (".py",), skip_dir, skip_file, max_bytes)


def c_files(root: Path, max_bytes: Optional[int] = MAX_FILE_BYTES) -> Tuple[List[str], List[Dict[str, str]]]:
    """The workspace's C source and header files (`.c`, `.h`), with the same ignore rules as the Python files: a
    separate listing, so nothing that reads Python is ever handed C (format contracts, formats/c_emits.py)."""
    return _walk(root, (".c", ".h"), None, None, max_bytes)


def _walk(root: Path, suffixes: Tuple[str, ...], skip_dir: Optional[Callable[[str], bool]],
          skip_file: Optional[Callable[[str], bool]],
          max_bytes: Optional[int]) -> Tuple[List[str], List[Dict[str, str]]]:
    root = Path(root).resolve()
    files: List[str] = []
    skipped: List[Dict[str, str]] = []
    rules: List[Rule] = []
    for base, dirs, names in os.walk(root, followlinks=False):
        here = Path(base)
        rel_base = "" if here == root else here.relative_to(root).as_posix()
        gitignore = here / ".gitignore"
        if gitignore.is_file() and not _is_link(gitignore):
            try:
                rules = rules + parse_gitignore(gitignore.read_text(encoding="utf-8", errors="replace"), rel_base)
            except OSError:
                pass
        keep = []
        for d in sorted(dirs):
            rel = f"{rel_base}/{d}" if rel_base else d
            if d.startswith(".") or d in IGNORED_DIRS or _is_link(here / d) or ignored(rules, rel, True):
                continue
            if skip_dir and skip_dir(rel):
                continue
            keep.append(d)
        dirs[:] = keep
        for name in sorted(names):
            if not name.endswith(suffixes):
                continue
            rel = f"{rel_base}/{name}" if rel_base else name
            if name.startswith(".") or ignored(rules, rel, False) or (skip_file and skip_file(rel)):
                continue
            path = here / name
            if _is_link(path):
                skipped.append({"file": rel, "reason": "a link, which the map does not follow"})
                continue
            try:
                size = os.lstat(path).st_size
            except OSError:
                continue
            if max_bytes is not None and size > max_bytes:
                skipped.append({"file": rel, "reason": f"{size // 1024} KB, larger than the map reads "
                                                       f"({max_bytes // 1024} KB)"})
                continue
            files.append(rel)
    return files, skipped
