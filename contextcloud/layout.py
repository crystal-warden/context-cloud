"""Where a project keeps what Context Cloud reads and writes, and which of its files are tests.

A host that embeds Context Cloud (an editor, a course platform, a build tool) lives with its own folder names, its own
test folder and files it puts in place and replaces. Those are values, not code, so they sit in one frozen record that
the answers module takes as an argument. `Layout()` is the plain default for any repository: state in `.contextcloud`,
tests under `tests/` or named `test_*.py` and `*_test.py`, nothing skipped beyond what the workspace module already
leaves out.
"""
from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Tuple

from contextcloud.events import CERTAINTY_WORDS


def under(file: str, paths: Tuple[str, ...]) -> bool:
    """Whether the slash separated path `file` is one of `paths` or inside one of them."""
    return any(file == path or file.startswith(path + "/") for path in paths)


def environment_paths(name: str) -> Tuple[str, ...]:
    """The comma separated paths in an environment variable, from the project root, without surrounding slashes."""
    pieces = (piece.strip().strip("/") for piece in os.environ.get(name, "").split(","))
    return tuple(piece for piece in pieces if piece)


@dataclass(frozen=True)
class Layout:
    state_dir: str = ".contextcloud"                 # the one writable folder: the index and the parser caches
    index_name: str = "answers.sqlite"               # the index file inside the state folder
    test_roots: Tuple[str, ...] = ("tests",)         # folders whose files are tests, answered apart as `testedBy`
    test_file_patterns: Tuple[str, ...] = ("test_*.py", "*_test.py")   # file names that are tests wherever they sit
    support_paths: Tuple[str, ...] = ()              # files a host puts in place and replaces: indexed, never the user's change
    skip_paths: Tuple[str, ...] = ()                 # files and folders left out of the index
    skip_dirs: Tuple[str, ...] = ("__pycache__", ".git", "node_modules")   # folder names left out at any depth
    skip_dir_prefixes: Tuple[str, ...] = ()          # folders whose name starts so are left out at any depth
    skip_environment: str = "CONTEXTCLOUD_SKIP"      # more skipped paths, comma separated
    support_environment: str = "CONTEXTCLOUD_SUPPORT_FILES"   # more support paths, comma separated
    link_resolvers: Tuple[str, ...] = ()             # link resolver names (links.py), else $CONTEXTCLOUD_LINKS
    certainty_words: Mapping[str, str] = None        # set below: the plain text word for each certainty
    event_note: str = "index"                        # the note the edit log keeps for a sync this layout runs

    def __post_init__(self) -> None:
        if self.certainty_words is None:
            object.__setattr__(self, "certainty_words", dict(CERTAINTY_WORDS))

    @property
    def index_file(self) -> Path:
        """The index, as a path from the project root."""
        return Path(self.state_dir) / self.index_name

    @property
    def cache_dir(self) -> Path:
        """Where Jedi and parso keep their caches, as a path from the project root."""
        return Path(self.state_dir) / "cache"

    def skipped_paths(self) -> Tuple[str, ...]:
        return self.skip_paths + environment_paths(self.skip_environment)

    def support_files(self) -> Tuple[str, ...]:
        """What the host supplies and replaces: indexed so calls into it resolve, but never the user's own changes."""
        return self.support_paths + environment_paths(self.support_environment)

    def skips_dir(self, relative: str) -> bool:
        """Whether the folder (a path from the root) is left out of the index."""
        name = relative.rsplit("/", 1)[-1]
        return (name in self.skip_dirs or name == self.state_dir or name.startswith(self.skip_dir_prefixes)
                or under(relative, self.skipped_paths()))

    def skips_file(self, relative: str) -> bool:
        return under(relative, self.skipped_paths())

    def is_test(self, file: str) -> bool:
        """Whether the file is a test: inside a test root, or named like one."""
        name = file.rsplit("/", 1)[-1]
        return under(file, self.test_roots) or any(fnmatch.fnmatchcase(name, pattern) for pattern in self.test_file_patterns)
