"""Python's own parser, read as the project's environment reads it.

Facts must depend on the indexed project and its declared environment, not on the interpreter that runs Context Cloud.
Two things in `ast.parse` follow the running interpreter, and both are made to follow the environment here:

* the grammar: `declare(version)` (the indexer does it from the environment's version) is passed as `feature_version`, so
  a file using syntax the environment's Python does not have (`match` in a 3.9 environment) does not parse, whichever
  interpreter runs Context Cloud;
* the `from __future__` check: 3.14's `ast.parse` raises on a feature the standard library does not define
  (`from __future__ import rested_snopes`, `braces`) where 3.12's reads the file, and checks them later, when it compiles.
  That is a check of the compiler, not of the grammar, so a file whose only error is that one is read with the
  statement's module name masked (same length, so every position stays), and the name is put back in the tree.

A file that does not parse is still `None`/`SyntaxError`, never a quiet difference: `files.error_nodes` and the absence of
its flows record it. What this cannot do is read syntax newer than the environment's that `feature_version` does not
police (3.14's template strings read by a 3.14 interpreter for a 3.12 environment); that is a known limit.
"""
from __future__ import annotations

import ast
import io
import sys
import tokenize
from typing import Optional, Tuple

_MASK = "__futur3__"          # `__future__` with a digit: the same length, and not the module the compiler checks
_declared: list = [None]      # (major, minor) of the declared environment, or None (the running interpreter's)


def declare(version: Optional[str]) -> None:
    """The environment's Python version (`3.12.4`, `3.12`), as `external.discover` reads it; None or unreadable forgets it."""
    try:
        major, minor = (int(part) for part in str(version).split(".")[:2])
    except (TypeError, ValueError):
        _declared[0] = None
        return
    _declared[0] = (major, minor)


def declared() -> Optional[Tuple[int, int]]:
    return _declared[0]


def grammar_version() -> str:
    """The version parso reads with: the environment's, else the running interpreter's (parso keeps to the grammars it has)."""
    major, minor = _declared[0] or sys.version_info[:2]
    return f"{major}.{minor}"


def _feature_version() -> Optional[Tuple[int, int]]:
    """`feature_version` runs from (3, 7) to the running interpreter's own minor; None when nothing is declared."""
    if _declared[0] is None or _declared[0][0] != 3 or sys.version_info[0] != 3:
        return None
    return (3, min(max(_declared[0][1], 7), sys.version_info[1]))


def _mask_future(text: str) -> str:
    """The text with each statement `from __future__ import ...` reading `_MASK` for the module name."""
    lines = text.split("\n")
    previous = None
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, ValueError):
        return text
    for position, token in enumerate(tokens):
        if (token.type == tokenize.NAME and token.string == "from" and position + 1 < len(tokens)
                and tokens[position + 1].string == "__future__"
                and (previous is None or previous.type in (tokenize.NEWLINE, tokenize.NL, tokenize.INDENT,
                                                           tokenize.DEDENT, tokenize.COMMENT)
                     or previous.string == ";")):
            row, col = tokens[position + 1].start
            line = lines[row - 1]
            lines[row - 1] = line[:col] + _MASK + line[col + len("__future__"):]
        previous = token
    return "\n".join(lines)


def _unmask(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _MASK:
            node.module = "__future__"
    return tree


def parse(text: str, mode: str = "exec") -> ast.AST:
    """`ast.parse(text)` as the declared environment's Python reads it. Raises SyntaxError, ValueError (a null byte),
    RecursionError and MemoryError as `ast.parse` does."""
    feature = _feature_version()
    kwargs = {"feature_version": feature} if feature else {}
    try:
        return ast.parse(text, mode=mode, **kwargs)
    except SyntaxError as error:
        if not (str(error.msg).startswith("future feature ") or error.msg == "not a chance"):
            raise
        masked = _mask_future(text)
        if masked == text:
            raise
        return _unmask(ast.parse(masked, mode=mode, **kwargs))
