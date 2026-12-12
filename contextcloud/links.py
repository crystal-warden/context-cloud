"""Links a test makes to code that Jedi cannot follow, found by a resolver the host chooses.

Jedi follows an import statement and a call. It does not follow a module named by a string, so a test that loads the
code under test with `importlib.import_module("pkg.mod")` and calls what comes back reaches code the index shows no
test for. A link resolver reads one file's text and says which functions the file reaches in a way it can spell out. The
indexer writes each link as a `heuristic` call with `via = 'link'`, never `semantic`, since a module named by a string
is a guess about what runs.

A resolver is a function `resolver(file, text, module, modules, read) -> LinkResult`:

- `file` and `module` are the file's path from the root and its dotted module name; `modules` is every module the
  index knows, so a resolver links only to code that exists.
- `read(path)` returns the text of another file of the repository, or None when the index does not read it. A resolver
  that reads another file to decide its links lists it in `LinkResult.reads`, so the indexer reads this file again
  when that one changes.

Resolvers are named as `package.module:function`, because the worker processes that resolve files in parallel import
them by name. `CONTEXTCLOUD_LINKS` holds a comma separated list and `Indexer(link_resolvers=...)` takes the same names.
`contextcloud.string_links:string_imports` follows `importlib.import_module("literal")`. None are on by default: a
repository gets no link it did not ask for.
"""
from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from typing import Callable, Optional, Set, Tuple

ENVIRONMENT_NAME = "CONTEXTCLOUD_LINKS"


@dataclass(frozen=True)
class Link:
    """One link from a function (or a test file's module level) to a name in the repository."""
    subject: str
    line: int
    target: str
    text: str            # the call or argument as written, so a call Jedi left unresolved there can be replaced
    direct: bool         # a call the test makes itself, not a function it passes to something that calls it
    note: str            # why the link exists, kept as the edge's reason


@dataclass(frozen=True)
class LinkResult:
    links: Tuple[Link, ...] = ()
    reads: Tuple[str, ...] = ()


Reader = Callable[[str], Optional[str]]
LinkResolver = Callable[[str, str, str, Set[str], Reader], LinkResult]


def configured_names(environment=None) -> Tuple[str, ...]:
    """The resolver names the environment asks for, in order."""
    text = (os.environ if environment is None else environment).get(ENVIRONMENT_NAME, "")
    return tuple(name.strip() for name in text.split(",") if name.strip())


def load(name: str) -> LinkResolver:
    """The resolver named `package.module:function`. A name that cannot be loaded is an error, not a skipped resolver:
    a repository that asked for a link and silently got none would read as tested by nothing."""
    module_name, separator, function_name = name.partition(":")
    if not separator or not module_name or not function_name:
        raise ValueError(f"a link resolver is named package.module:function, not {name!r}")
    return getattr(importlib.import_module(module_name), function_name)
