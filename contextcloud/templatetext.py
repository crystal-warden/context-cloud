"""A Django template file read as text, never run: what it loads, what it extends or includes, and the tags and filters it uses.

The reader follows the tokenizer Django's own template lexer uses (a tag, a variable or a comment sits on one line between its
delimiters, and `comment` and `verbatim` blocks hide what is inside them), and keeps only what a later pass needs to ask
whether a registered tag or filter runs when the template renders:

1. `loads`, each `{% load a b %}` and `{% load x y from lib %}` with the line it sits on. Django takes a load into account from
   that point to the end of the file, whatever block it is inside, so each use remembers the loads before it.
2. `uses`, every tag name and every filter name the file writes, wherever it is. These are evidence that a template uses a
   function, and nothing more.
3. a tree of the nodes that run on every render of the template (`certain_nodes`): the tag and variable uses at the top level
   of the file, inside a `{% with %}`, `{% spaceless %}` or `{% autoescape %}`, or inside a `{% block %}`, and the literal
   `{% include %}` calls found in those places. Anything inside an `{% if %}`, a `{% for %}`, a tag this reader does not know
   that has a matching `{% end... %}`, or any other construct that may skip its body is left out of the tree. A filter written
   in a tag's arguments is a use but never a node of the tree, because the tag may not evaluate it.

`extends` is the literal name of the parent template when the first tag is `{% extends "name" %}`. `nonliteral` is true when an
`{% extends %}` or `{% include %}` anywhere in the file names its template by anything other than a string literal, and
`broken` when the end tags do not pair up, which this reader does not guess about.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

TOKEN = re.compile(r"({%.*?%}|{{.*?}}|{#.*?#})")

# Tags with a body, each with the end tag Django's own parser looks for.
BLOCK_TAGS = frozenset((
    "if", "for", "with", "block", "ifchanged", "spaceless", "autoescape", "filter", "cache", "blocktrans", "blocktranslate",
    "localize", "language", "timezone", "localtime", "comment", "verbatim", "ifequal", "ifnotequal"))
# Of those, the ones whose body always renders once, so what is written in it runs whenever the template renders.
TRANSPARENT = frozenset(("with", "spaceless", "autoescape"))
# Tags that only mark a place inside a body and have no end tag of their own.
INSIDE = frozenset(("else", "elif", "empty", "plural"))
# Tags this reader handles by name, which are never a registered function's use.
HANDLED = frozenset(("load", "extends", "include", "comment", "verbatim", "block")) | INSIDE


@dataclass(frozen=True)
class Use:
    kind: str                            # "tag" or "filter"
    name: str
    line: int
    loaded: Tuple[Tuple[str, Optional[Tuple[str, ...]]], ...]    # (library, only these names or None) loaded before it
    in_argument: bool                    # a filter written in a tag's arguments


@dataclass
class Node:
    """One place in the tree of what runs on every render: a use, an include or a block with its own nodes."""
    kind: str                            # "use", "include" or "block"
    name: Optional[str] = None           # the block's name, or the literal template name of an include
    line: int = 0
    use: Optional[Use] = None
    children: List["Node"] = field(default_factory=list)


@dataclass
class Parsed:
    extends: Optional[str] = None
    nonliteral: bool = False
    broken: bool = False
    uses: List[Use] = field(default_factory=list)
    certain_nodes: List[Node] = field(default_factory=list)
    blocks: Dict[str, Node] = field(default_factory=dict)       # every block of the file, by name, wherever it is
    loads: List[Tuple[int, List[str], Optional[List[str]]]] = field(default_factory=list)


def _split(text: str) -> List[str]:
    """The words of a tag's contents, with a quoted run kept whole as Django's `split_contents` does."""
    try:
        return shlex.split(text, posix=False)
    except ValueError:
        return text.split()


def _literal(word: str) -> Optional[str]:
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "\"'":
        return word[1:-1]
    return None


def _filters(expression: str) -> List[str]:
    """The filter names of a variable expression `value|name:arg|other`, splitting only where a `|` is outside a quote."""
    pieces: List[str] = []
    current: List[str] = []
    quote = ""
    for char in expression:
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
            current.append(char)
        elif char == "|":
            pieces.append("".join(current))
            current = []
        else:
            current.append(char)
    pieces.append("".join(current))
    names = []
    for piece in pieces[1:]:
        name = re.match(r"\s*([A-Za-z_][\w]*)", piece)
        if name:
            names.append(name.group(1))
    return names


def parse(text: str) -> Parsed:
    parsed = Parsed()
    tokens = TOKEN.split(text)
    closers = {match.group(1) for match in re.finditer(r"{%\s*end(\w+)", text)}
    containers = BLOCK_TAGS | {name for name in closers if name not in BLOCK_TAGS}
    loaded: Tuple[Tuple[str, Optional[Tuple[str, ...]]], ...] = ()
    stack: List[Tuple[str, List[Node], bool]] = [("", parsed.certain_nodes, True)]    # (tag, nodes, runs on every render)
    line = 1
    skipping = ""                       # the end tag name while inside `comment` or `verbatim`
    first_tag = True
    for position, token in enumerate(tokens):
        here = line
        line += token.count("\n")
        if position % 2 == 0 or token.startswith("{#"):      # the split puts text at even places and a matched token at odd ones
            continue
        if token.startswith("{%"):
            words = _split(token[2:-2].strip())
            if not words:
                continue
            name = words[0]
            if skipping:
                if name == skipping:
                    skipping = ""
                continue
            if name in ("comment", "verbatim"):
                skipping = "end" + name
                first_tag = False
                continue
            if name == "extends" and first_tag and len(words) == 2 and _literal(words[1]) is not None:
                parsed.extends = _literal(words[1])
                first_tag = False
                continue
            first_tag = False
            if name == "extends":
                parsed.nonliteral = parsed.nonliteral or len(words) != 2 or _literal(words[1]) is None
                continue
            if name == "load":
                _read_load(parsed, words, here)
                loaded = _loaded(parsed)
                continue
            if name == "include":
                _argument_filters(parsed, words, here, loaded)
                target = _literal(words[1]) if len(words) > 1 else None
                if target is None:
                    parsed.nonliteral = True
                elif stack[-1][2]:
                    stack[-1][1].append(Node("include", target, here))
                continue
            if name.startswith("end") and name[3:] in containers:
                _close(parsed, stack, name[3:])
                continue
            runs = stack[-1][2]
            if name in INSIDE:
                continue
            if name == "block":
                block_name = words[1] if len(words) > 1 else ""
                node = Node("block", block_name, here)
                if block_name in parsed.blocks:
                    parsed.broken = True
                parsed.blocks[block_name] = node
                if runs:
                    stack[-1][1].append(node)
                stack.append(("block", node.children, True))    # a block that renders runs its body, wherever it sits
                continue
            if name not in HANDLED:
                use = Use("tag", name, here, loaded, False)
                parsed.uses.append(use)
                if runs:
                    stack[-1][1].append(Node("use", name, here, use))
            _argument_filters(parsed, words, here, loaded)
            if name in containers:
                stack.append((name, stack[-1][1], runs and name in TRANSPARENT))
                if not (runs and name in TRANSPARENT):
                    stack[-1] = (name, [], False)
        elif not skipping:
            expression = token[2:-2]
            for filter_name in _filters(expression):
                use = Use("filter", filter_name, here, loaded, False)
                parsed.uses.append(use)
                if stack[-1][2]:
                    stack[-1][1].append(Node("use", filter_name, here, use))
    if len(stack) != 1:
        parsed.broken = True
    return parsed


def _argument_filters(parsed: Parsed, words: List[str], line: int, loaded) -> None:
    for word in words[1:]:
        for filter_name in _filters(word):
            parsed.uses.append(Use("filter", filter_name, line, loaded, True))


def _loaded(parsed: Parsed) -> Tuple[Tuple[str, Optional[Tuple[str, ...]]], ...]:
    found = []
    for _line, libraries, names in parsed.loads:
        for library in libraries:
            found.append((library, tuple(names) if names else None))
    return tuple(found)


def _read_load(parsed: Parsed, words: List[str], line: int) -> None:
    rest = words[1:]
    if len(rest) >= 3 and rest[-2] == "from":
        parsed.loads.append((line, [rest[-1]], rest[:-2]))
    else:
        parsed.loads.append((line, rest, None))


def _close(parsed: Parsed, stack: List[Tuple[str, List[Node], bool]], name: str) -> None:
    """Pop the open tag `name`; an end tag that is not the innermost open one is a template Django would refuse."""
    if len(stack) > 1 and stack[-1][0] == name:
        stack.pop()
    else:
        parsed.broken = True
