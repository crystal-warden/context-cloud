"""The syntax layer: parso parses a file's text into a concrete syntax tree, and this module
shapes that tree into the nodes the Walker turns into sites for the semantic layer to resolve.

parso is Jedi's own pure-Python parser, with error recovery for unsaved editor buffers and no
native or network dependencies.

Every site carries the position Jedi needs to resolve it: a 1 based line and a 0 based column at
the start of the identifier that names the thing.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple

import ast

import parso

from contextcloud import pyparse


@dataclass
class Node:
    node_id: int
    parent_id: Optional[int]
    sibling_index: int
    type: str
    name: str
    line: int          # 1 based
    col: int           # 0 based, as Jedi counts
    end_line: int
    end_col: int
    children: List["Node"] = field(default_factory=list)
    parent: Optional["Node"] = None

    def named_children(self) -> List["Node"]:
        """Children that are syntax, not punctuation or keywords."""
        return [child for child in self.children if child.type[:1].isalpha() and child.type not in KEYWORDS]


KEYWORDS = {"def", "class", "import", "from", "as", "return", "for", "in", "if", "else", "elif", "while",
            "with", "lambda", "pass", "not", "and", "or", "is", "async", "await", "yield", "del", "global",
            "nonlocal", "try", "except", "finally", "raise", "assert", "break", "continue"}


@dataclass
class Definition:
    symbol: str
    symbol_kind: str     # function, class, method, variable, parameter
    line: int
    col: int


@dataclass
class ImportSite:
    local_name: str
    line: int
    col: int             # position of the name the import binds, for resolution
    # The scope the name is bound in, and what is bound as written: `pkg.mod` for `import pkg.mod as m`, `pkg` for
    # `import pkg.mod`, `.mod.f` for `from .mod import f` (relative names keep their dots; the indexer makes them absolute).
    scope: Optional[str] = None
    source: Optional[str] = None


@dataclass
class StarImport:
    """`from mod import *`: binds every name `mod` exports (its `__all__`, else its names without a leading underscore)."""
    scope: str
    module: str          # as written, relative dots kept
    line: int
    col: int


@dataclass
class CallSite:
    """A call, placed at the name of its callee. `line` and `col` are where that name is, which for a call whose
    expression spans lines (`sep.join(` with its argument and `).encode()` below, a chain broken after `(` or `.`, a
    backslash continuation) is not the line the expression starts on; Jedi is asked at that place."""
    caller: str
    line: int            # the line of the callee's name (of the whole call when the callee is not a name)
    col: Optional[int]   # the identifier naming the callee; None when the callee is not a name
    callee_text: str
    receiver_col: Optional[int] = None   # for `x.m()`, the position of `x` when it is a plain name
    name_col: Optional[int] = None       # for `f()`, the position of `f`
    receiver_line: Optional[int] = None  # the line `x` is on, when the receiver is a plain name: it may be above `m`
    receiver_callee: Optional[str] = None  # for `C().m()` and `f(x).m()`, the plain name the receiver is called through
    receiver_at: Optional[Tuple[int, int]] = None  # (line, col) of the name that ends the receiver: `x`, `tool` in `self.tool`, `C` in `C()`
    owner_at: Optional[Tuple[int, int]] = None     # for `a.b.m()` and `a.b.f().m()`, where the name that ends `a` is: the object `b` is read from


@dataclass
class DecoratorSite:
    symbol: str          # the function or class the decorator applies to
    line: int
    col: int             # position of the name the decorator is written with, for resolution


@dataclass
class ClassBase:
    cls: str
    line: int
    col: int             # position of the base class name, for resolution


@dataclass
class AttributeWrite:
    function: str
    attribute: str
    binding_name: Optional[str]  # the identifier written through, None when the base is not a name
    line: int
    binding_col: Optional[int]
    # A patch by string (`mock.patch("pkg.mod.f")`) names the object written through as text: its dotted
    # name, taken as written and not resolved; `binding_col` is then the string's position.
    binding_target: Optional[str] = None
    # A write through a dotted name (`orders.Ledger.apply = ...`): `binding_name` and `binding_col` are its last
    # name (`Ledger`), and the binding is kept only when that name is a module or a class.
    binding_dotted: bool = False


@dataclass
class Read:
    name: str
    line: int
    col: int


@dataclass
class FileSyntax:
    module: str
    definitions: List[Definition]
    imports: List[ImportSite]
    calls: List[CallSite]
    writes: List[AttributeWrite]
    reads: List[Read]
    error_nodes: int
    bases: List[ClassBase] = field(default_factory=list)
    decorators: List[DecoratorSite] = field(default_factory=list)
    stars: List[StarImport] = field(default_factory=list)
    # The names a module-level `__all__` lists, None without one; `exports_open` when it is not only string literals
    # (`__all__ = base.__all__ + [...]`), so it may list more.
    exports: Optional[List[str]] = None
    exports_open: bool = False

    def export(self, names: Optional[List[str]]) -> None:
        """A module-level `__all__` binding or extension: its literal names, or None when they are not all literals."""
        if self.exports is None:
            self.exports = []
        if names is None:
            self.exports_open = True
        else:
            self.exports.extend(name for name in names if name not in self.exports)


_AUG_OPS = {"+=", "-=", "*=", "/=", "//=", "%=", "@=", "&=", "|=", "^=", ">>=", "<<=", "**="}
_SIMPLE_STMT = {
    "return_stmt": "return_statement",
    "raise_stmt": "raise_statement",
    "assert_stmt": "assert_statement",
    "del_stmt": "delete_statement",
    "global_stmt": "global_statement",
    "nonlocal_stmt": "nonlocal_statement",
}
_KEYWORD_STMT = {
    "pass": "pass_statement",
    "break": "break_statement",
    "continue": "continue_statement",
}


def _end_pos(pn) -> Tuple[int, int]:
    """parso includes a trailing newline leaf inside suites and statements; strip it so definition
    end lines stay on the last line of the body rather than the line after."""
    if not hasattr(pn, "children"):
        return pn.end_pos
    stack = [pn]
    last = None
    while stack:
        cur = stack.pop()
        if hasattr(cur, "children"):
            stack.extend(reversed(cur.children))
        elif cur.type not in ("newline", "endmarker") and cur.value != "":
            last = cur
    return last.end_pos if last is not None else pn.end_pos


def _make(kind: str, name: str, start: Tuple[int, int], end: Tuple[int, int],
          children: Optional[List[Node]] = None) -> Node:
    return Node(0, None, 0, kind, name, start[0], start[1], end[0], end[1], children or [])


def _wrap_dotted(pn) -> Node:
    """parso leaves single-segment module and import names as bare Name leaves; the Walker expects
    every non-aliased import child to be a `dotted_name` wrapping `identifier` children."""
    if pn.type == "name":
        return _make("dotted_name", pn.value, pn.start_pos, pn.end_pos, [_convert(pn)])
    if pn.type == "dotted_name":
        return _make("dotted_name", pn.get_code(include_prefix=False), pn.start_pos, _end_pos(pn),
                     [_convert(c) for c in pn.children])
    return _convert(pn)


def _convert_arg(pn) -> List[Node]:
    if pn.type == "arglist":
        out: List[Node] = []
        for c in pn.children:
            out.extend(_convert_arg(c))
        return out
    if pn.type == "argument":
        ch = pn.children
        if len(ch) >= 3 and ch[1].type == "operator" and ch[1].value == "=":
            k, eq, v = _convert(ch[0]), _convert(ch[1]), _convert(ch[2])
            rest = [_convert(x) for x in ch[3:]]
            return [_make("keyword_argument", ch[0].get_code(include_prefix=False),
                          pn.start_pos, _end_pos(ch[2]), [k, eq, v]), *rest]
        if len(ch) >= 2 and ch[0].type == "operator" and ch[0].value in ("*", "**"):
            kind = "dictionary_splat" if ch[0].value == "**" else "list_splat"
            return [_make(kind, "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])]
        return [_make("generator_expression", "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])]
    return [_convert(pn)]


def _convert_target(pn) -> Node:
    """Unpack parso's intermediate `testlist_comp` inside bracketed assignment targets so `_identifiers`
    sees `identifier` children directly under `list_pattern` and `tuple_pattern`."""
    if pn.type in ("testlist_star_expr", "exprlist", "testlist"):
        return _make("pattern_list", "", pn.start_pos, _end_pos(pn), [_convert_target(c) for c in pn.children])
    if pn.type == "atom":
        ch = pn.children
        if ch and ch[0].type == "operator" and ch[0].value in ("(", "["):
            is_list = ch[0].value == "["
            if len(ch) == 3 and ch[1].type == "testlist_comp":
                inner = [_convert_target(x) for x in ch[1].children]
                kind = "list_pattern" if is_list else "tuple_pattern"
                return _make(kind, "", pn.start_pos, _end_pos(pn), [_convert(ch[0]), *inner, _convert(ch[-1])])
            if not is_list and len(ch) == 3:
                return _make("parenthesized_expression", "", pn.start_pos, _end_pos(pn),
                             [_convert(ch[0]), _convert_target(ch[1]), _convert(ch[2])])
    return _convert(pn)


def _convert_param(pn) -> List[Node]:
    ch = list(pn.children)
    trailing = [_convert(ch.pop())] if ch and ch[-1].type == "operator" and ch[-1].value == "," else []
    star_op = ch.pop(0) if ch and ch[0].type == "operator" and ch[0].value in ("*", "**") else None
    ident_node = colon_node = type_node = eq_node = default_node = None
    if ch and ch[0].type == "tfpdef":
        tfp = ch.pop(0)
        ident_node = _convert(tfp.children[0])
        colon_node = _convert(tfp.children[1])
        ann = _convert(tfp.children[2])
        type_node = _make("type", tfp.children[2].get_code(include_prefix=False),
                          tfp.children[2].start_pos, _end_pos(tfp.children[2]), [ann])
    elif ch and ch[0].type == "name":
        ident_node = _convert(ch.pop(0))
    if len(ch) >= 2 and ch[0].type == "operator" and ch[0].value == "=":
        eq_node, default_node = _convert(ch[0]), _convert(ch[1])
    if ident_node is None:
        return ([_convert(star_op)] if star_op is not None else []) + trailing
    last_part = default_node or type_node or ident_node
    end = (last_part.end_line, last_part.end_col)
    if star_op is not None:
        splat_kind = "dictionary_splat_pattern" if star_op.value == "**" else "list_splat_pattern"
        splat = _make(splat_kind, star_op.value + ident_node.name, star_op.start_pos,
                      (ident_node.end_line, ident_node.end_col), [_convert(star_op), ident_node])
        param = _make("typed_parameter", "", star_op.start_pos, end, [splat, colon_node, type_node]) if type_node else splat
    elif type_node is not None and default_node is not None:
        param = _make("typed_default_parameter", ident_node.name, (ident_node.line, ident_node.col), end,
                      [ident_node, colon_node, type_node, eq_node, default_node])
    elif type_node is not None:
        param = _make("typed_parameter", ident_node.name, (ident_node.line, ident_node.col), end,
                      [ident_node, colon_node, type_node])
    elif default_node is not None:
        param = _make("default_parameter", ident_node.name, (ident_node.line, ident_node.col), end,
                      [ident_node, eq_node, default_node])
    else:
        param = ident_node
    return [param, *trailing]


def _convert(pn) -> Node:
    t = pn.type
    if not hasattr(pn, "children"):
        if t == "name":
            return _make("identifier", pn.value, pn.start_pos, pn.end_pos)
        if t == "keyword":
            if pn.value in ("True", "False", "None"):
                return _make(pn.value.lower(), pn.value, pn.start_pos, pn.end_pos)
            return _make(pn.value, "", pn.start_pos, pn.end_pos)
        if t == "operator":
            return _make("ellipsis" if pn.value == "..." else pn.value,
                         "..." if pn.value == "..." else "", pn.start_pos, pn.end_pos)
        if t == "number":
            kind = "float" if ("." in pn.value or "e" in pn.value.lower()) else "integer"
            return _make(kind, pn.value, pn.start_pos, pn.end_pos)
        if t == "string":
            return _make("string", pn.value, pn.start_pos, pn.end_pos)
        if t == "error_leaf":
            return _make("ERROR", pn.value, pn.start_pos, pn.end_pos)
        return _make(t, getattr(pn, "value", ""), pn.start_pos, pn.end_pos)

    if t == "fstring_conversion":
        # parso parses `!r` as `[Operator('!'), Name('r')]`; suppress the child so `r` is not seen as a variable read.
        return _make("type_conversion", pn.get_code(include_prefix=False), pn.start_pos, _end_pos(pn), [])

    if t == "file_input":
        children: List[Node] = []
        for c in pn.children:
            if c.type not in ("newline", "endmarker"):
                children.extend(_convert_stmt(c))
        return _make("module", "", (1, 0), pn.end_pos, children)

    if t == "error_node":
        children = [_convert(c) for c in pn.children if c.type not in ("newline", "endmarker", "error_leaf")]
        return _make("ERROR", pn.get_code(include_prefix=False), pn.start_pos, _end_pos(pn), children)

    if t == "decorated":
        children = []
        for c in pn.children:
            if c.type == "decorators":
                children.extend(_convert(d) for d in c.children)
            elif c.type == "decorator":
                children.append(_convert(c))
            else:
                children.extend(_convert_stmt(c))
        return _make("decorated_definition", "", pn.start_pos, _end_pos(pn), children)

    if t == "decorator":
        return _make("decorator", "", pn.start_pos, _end_pos(pn),
                     [_convert(c) for c in pn.children if c.type != "newline"])

    if t == "async_stmt":
        kw = _convert(pn.children[0])
        inner = _convert(pn.children[1])
        inner.children.insert(0, kw)
        inner.line, inner.col = kw.line, kw.col
        return inner

    if t == "funcdef":
        children, ch, i = [], pn.children, 0
        while i < len(ch):
            c = ch[i]
            if c.type == "operator" and c.value == "->":
                children.append(_convert(c))
                ann = ch[i + 1]
                children.append(_make("type", ann.get_code(include_prefix=False),
                                      ann.start_pos, _end_pos(ann), [_convert(ann)]))
                i += 2
                continue
            children.append(_convert(c))
            i += 1
        name = next((c.name for c in children if c.type == "identifier"), "")
        return _make("function_definition", name, pn.start_pos, _end_pos(pn), children)

    if t == "parameters":
        children = []
        for c in pn.children:
            if c.type == "param":
                children.extend(_convert_param(c))
            else:
                children.append(_convert(c))
        return _make("parameters", "", pn.start_pos, _end_pos(pn), children)

    if t == "classdef":
        children, ch, i = [], pn.children, 0
        while i < len(ch):
            c = ch[i]
            if c.type == "operator" and c.value == "(":
                rparen_idx = next((j for j in range(i + 1, len(ch)) if ch[j].type == "operator" and ch[j].value == ")"), None)
                if rparen_idx is not None:
                    arg_children = [_convert(c)]
                    for mid in ch[i + 1:rparen_idx]:
                        arg_children.extend(_convert_arg(mid))
                    arg_children.append(_convert(ch[rparen_idx]))
                    children.append(_make("argument_list", "", c.start_pos, ch[rparen_idx].end_pos, arg_children))
                    i = rparen_idx + 1
                    continue
            children.append(_convert(c))
            i += 1
        name = next((c.name for c in children if c.type == "identifier"), "")
        return _make("class_definition", name, pn.start_pos, _end_pos(pn), children)

    if t == "suite":
        children = []
        for c in pn.children:
            if c.type != "newline":
                children.extend(_convert_stmt(c))
        start = (children[0].line, children[0].col) if children else pn.start_pos
        return _make("block", "", start, _end_pos(pn), children)

    if t == "import_name":
        children = []
        for c in pn.children:
            if c.type == "keyword":
                children.append(_convert(c))
            elif c.type == "dotted_as_names":
                for sub in c.children:
                    if sub.type == "dotted_as_name":
                        children.append(_make("aliased_import", sub.children[-1].value, sub.start_pos, _end_pos(sub),
                                              [_wrap_dotted(sub.children[0]), _convert(sub.children[1]), _convert(sub.children[2])]))
                    elif sub.type in ("name", "dotted_name"):
                        children.append(_wrap_dotted(sub))
                    else:
                        children.append(_convert(sub))
            elif c.type == "dotted_as_name":
                children.append(_make("aliased_import", c.children[-1].value, c.start_pos, _end_pos(c),
                                      [_wrap_dotted(c.children[0]), _convert(c.children[1]), _convert(c.children[2])]))
            else:
                children.append(_wrap_dotted(c))
        return _make("import_statement", "", pn.start_pos, _end_pos(pn), children)

    if t == "import_from":
        ch = pn.children
        imp_idx = next((i for i, c in enumerate(ch) if c.type == "keyword" and c.value == "import"), 1)
        from_kw = _convert(ch[0])
        mid = ch[1:imp_idx]
        is_future = len(mid) == 1 and mid[0].type == "name" and mid[0].value == "__future__"
        children = [from_kw]
        if is_future:
            children.append(_make("__future__", "__future__", mid[0].start_pos, mid[0].end_pos))
        elif any(m.type == "operator" and m.value in (".", "...") for m in mid):
            rel_children = [_wrap_dotted(m) if m.type in ("name", "dotted_name") else _convert(m) for m in mid]
            children.append(_make("relative_import", "", mid[0].start_pos, _end_pos(mid[-1]), rel_children))
        elif mid:
            children.append(_wrap_dotted(mid[0]))
        children.append(_convert(ch[imp_idx]))
        for c in ch[imp_idx + 1:]:
            if c.type == "import_as_names":
                for sub in c.children:
                    if sub.type == "import_as_name":
                        children.append(_make("aliased_import", sub.children[-1].value, sub.start_pos, _end_pos(sub),
                                              [_wrap_dotted(sub.children[0]), _convert(sub.children[1]), _convert(sub.children[2])]))
                    elif sub.type == "name":
                        children.append(_wrap_dotted(sub))
                    else:
                        children.append(_convert(sub))
            elif c.type == "import_as_name":
                children.append(_make("aliased_import", c.children[-1].value, c.start_pos, _end_pos(c),
                                      [_wrap_dotted(c.children[0]), _convert(c.children[1]), _convert(c.children[2])]))
            elif c.type == "name":
                children.append(_wrap_dotted(c))
            elif c.type == "operator" and c.value == "*":
                children.append(_make("wildcard_import", "", c.start_pos, c.end_pos, [_convert(c)]))
            else:
                children.append(_convert(c))
        # tree-sitter-python labels `from __future__ import ...` as `future_import_statement`, so Walker
        # does not treat `annotations` as a module import site.
        stmt_type = "future_import_statement" if is_future else "import_from_statement"
        return _make(stmt_type, "", pn.start_pos, _end_pos(pn), children)

    if t == "expr_stmt":
        ch = pn.children
        if len(ch) == 3 and ch[1].type == "operator" and ch[1].value in _AUG_OPS:
            return _make("augmented_assignment", "", pn.start_pos, _end_pos(pn),
                         [_convert_target(ch[0]), _convert(ch[1]), _convert(ch[2])])
        if len(ch) == 2 and ch[1].type == "annassign":
            ann = ch[1].children
            ann_expr = ann[1]
            t_node = _make("type", ann_expr.get_code(include_prefix=False),
                           ann_expr.start_pos, _end_pos(ann_expr), [_convert(ann_expr)])
            rest = [_convert(ann[0]), t_node]
            if len(ann) >= 4:
                rest.extend([_convert(ann[2]), _convert(ann[3])])
            return _make("assignment", "", pn.start_pos, _end_pos(pn), [_convert_target(ch[0]), *rest])
        rhs = _convert(ch[-1])
        for i in range(len(ch) - 3, -1, -2):
            lhs = _convert_target(ch[i])
            eq = _convert(ch[i + 1])
            rhs = _make("assignment", "", ch[i].start_pos, _end_pos(pn), [lhs, eq, rhs])
        return rhs

    if t == "for_stmt":
        ch = pn.children
        children = [_convert(ch[0]), _convert_target(ch[1]), _convert(ch[2]), _convert(ch[3]), _convert(ch[4]), _convert(ch[5])]
        if len(ch) > 6:
            children.append(_make("else_clause", "", ch[6].start_pos, _end_pos(ch[-1]), [_convert(x) for x in ch[6:]]))
        return _make("for_statement", "", pn.start_pos, _end_pos(pn), children)

    if t == "if_stmt":
        ch = pn.children
        children = [_convert(ch[0]), _convert(ch[1]), _convert(ch[2]), _convert(ch[3])]
        i = 4
        while i < len(ch):
            if ch[i].type == "keyword" and ch[i].value == "elif":
                clause = [_convert(ch[i]), _convert(ch[i + 1]), _convert(ch[i + 2]), _convert(ch[i + 3])]
                children.append(_make("elif_clause", "", ch[i].start_pos, _end_pos(ch[i + 3]), clause))
                i += 4
            elif ch[i].type == "keyword" and ch[i].value == "else":
                clause = [_convert(ch[i]), _convert(ch[i + 1]), _convert(ch[i + 2])]
                children.append(_make("else_clause", "", ch[i].start_pos, _end_pos(ch[i + 2]), clause))
                i += 3
            else:
                children.append(_convert(ch[i]))
                i += 1
        return _make("if_statement", "", pn.start_pos, _end_pos(pn), children)

    if t == "while_stmt":
        return _make("while_statement", "", pn.start_pos, _end_pos(pn), [_convert(c) for c in pn.children])

    if t == "with_stmt":
        return _make("with_statement", "", pn.start_pos, _end_pos(pn), [_convert(c) for c in pn.children])

    if t == "try_stmt":
        ch = pn.children
        children, i = [], 0
        while i < len(ch):
            c = ch[i]
            if c.type == "except_clause" and i + 2 < len(ch):
                clause = [*(_convert(x) for x in c.children), _convert(ch[i + 1]), _convert(ch[i + 2])]
                children.append(_make("except_clause", "", c.start_pos, _end_pos(ch[i + 2]), clause))
                i += 3
            elif c.type == "keyword" and c.value in ("else", "finally") and i + 2 < len(ch):
                kind = "else_clause" if c.value == "else" else "finally_clause"
                clause = [_convert(c), _convert(ch[i + 1]), _convert(ch[i + 2])]
                children.append(_make(kind, "", c.start_pos, _end_pos(ch[i + 2]), clause))
                i += 3
            else:
                children.append(_convert(c))
                i += 1
        return _make("try_statement", "", pn.start_pos, _end_pos(pn), children)

    if t == "atom_expr":
        # parso flattens chains (`a.b(c)[d]`) into `[base, trailer, trailer, ...]`; fold left-to-right
        # into nested `attribute`, `call` and `subscript` nodes as tree-sitter-python does.
        ch = list(pn.children)
        await_kw = _convert(ch.pop(0)) if ch and ch[0].type == "keyword" and ch[0].value == "await" else None
        base_pn = ch[0]
        cur = _convert(base_pn)
        code_acc = base_pn.get_code(include_prefix=False)
        for tr in ch[1:]:
            code_acc += tr.get_code(include_prefix=True)
            tch = tr.children
            if tch[0].type == "operator" and tch[0].value == ".":
                dot, attr = _convert(tch[0]), _convert(tch[1])
                cur = _make("attribute", code_acc, (cur.line, cur.col), _end_pos(tr), [cur, dot, attr])
            elif tch[0].type == "operator" and tch[0].value == "(":
                arg_children = [_convert(tch[0])]
                for mid in tch[1:-1]:
                    arg_children.extend(_convert_arg(mid))
                arg_children.append(_convert(tch[-1]))
                args = _make("argument_list", "", tch[0].start_pos, _end_pos(tr), arg_children)
                cur = _make("call", cur.name, (cur.line, cur.col), _end_pos(tr), [cur, args])
            elif tch[0].type == "operator" and tch[0].value == "[":
                cur = _make("subscript", "", (cur.line, cur.col), _end_pos(tr), [cur, *(_convert(x) for x in tch)])
        if await_kw is not None:
            return _make("await", "", (await_kw.line, await_kw.col), _end_pos(pn), [await_kw, cur])
        return cur

    if t == "atom":
        ch = pn.children
        if ch and ch[0].type == "operator":
            op = ch[0].value
            if op == "[":
                if len(ch) == 3 and ch[1].type == "testlist_comp":
                    has_comp = any(x.type in ("sync_comp_for", "comp_for") for x in ch[1].children)
                    kind = "list_comprehension" if has_comp else "list"
                    return _make(kind, "", pn.start_pos, _end_pos(pn),
                                 [_convert(ch[0]), *(_convert(x) for x in ch[1].children), _convert(ch[2])])
                return _make("list", "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])
            if op == "(":
                if len(ch) == 3 and ch[1].type == "testlist_comp":
                    has_comp = any(x.type in ("sync_comp_for", "comp_for") for x in ch[1].children)
                    kind = "generator_expression" if has_comp else "tuple"
                    return _make(kind, "", pn.start_pos, _end_pos(pn),
                                 [_convert(ch[0]), *(_convert(x) for x in ch[1].children), _convert(ch[2])])
                if len(ch) == 2:
                    return _make("tuple", "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])
                return _make("parenthesized_expression", "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])
            if op == "{":
                return _make("dictionary", "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])
        return _make("atom", "", pn.start_pos, _end_pos(pn), [_convert(x) for x in ch])

    if t == "lambdef":
        return _make("lambda", "", pn.start_pos, _end_pos(pn), [_convert(c) for c in pn.children])

    if t in _SIMPLE_STMT:
        return _make(_SIMPLE_STMT[t], "", pn.start_pos, _end_pos(pn), [_convert(c) for c in pn.children])

    return _make(t, "", pn.start_pos, _end_pos(pn), [_convert(c) for c in pn.children])


def _convert_stmt(pn) -> List[Node]:
    if pn.type == "simple_stmt":
        out: List[Node] = []
        for c in pn.children:
            if c.type == "newline" or (c.type == "operator" and c.value == ";"):
                continue
            if c.type in ("import_name", "import_from") or c.type in _SIMPLE_STMT:
                out.append(_convert(c))
            elif c.type == "keyword" and c.value in _KEYWORD_STMT:
                out.append(_make(_KEYWORD_STMT[c.value], "", c.start_pos, c.end_pos, [_convert(c)]))
            else:
                inner = _convert(c)
                out.append(_make("expression_statement", "", (inner.line, inner.col),
                                 (inner.end_line, inner.end_col), [inner]))
        return out
    return [_convert(pn)]


class Parser:
    """Pure-Python parser backed by parso, emitting the tree shape Walker consumes."""

    def version(self) -> str:
        return parso.__version__

    def tree(self, text: str) -> Node:
        root = _convert(parso.parse(text, version=pyparse.grammar_version()))
        next_id = 0

        def number(node: Node, parent: Optional[Node], sibling: int) -> None:
            nonlocal next_id
            node.node_id = next_id
            next_id += 1
            node.parent = parent
            node.parent_id = parent.node_id if parent is not None else None
            node.sibling_index = sibling
            for idx, child in enumerate(node.children):
                number(child, node, idx)

        number(root, None, 0)
        return root

    def analyze(self, text: str, module: str) -> FileSyntax:
        from contextcloud.patchmodules import narrow_writes
        return narrow_writes(Walker(module).walk(self.tree(text)), text, module)


def _walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _identifiers(node: Node) -> Iterator[Node]:
    """Identifiers bound by an assignment target: a name, or the names inside a tuple or list pattern."""
    if node.type == "identifier":
        yield node
    elif node.type in ("pattern_list", "tuple_pattern", "list_pattern", "tuple", "list", "parenthesized_expression"):
        for child in node.named_children():
            yield from _identifiers(child)


GLOBALS_WRITERS = ("update", "setdefault", "pop", "__setitem__", "__delitem__")
# The forms of `patch.<name>(obj, "attribute", ...)` that replace an attribute of an object (`mock.patch.object`, and pytest-mock's
# `mocker.patch.object` and `mocker.patch.context_manager`, which is the same patch without the context manager warning).
PATCH_OBJECT_METHODS = ("object", "context_manager")


def _is_globals(node: Node) -> bool:
    """Whether a node is the call `globals()`."""
    return (node.type == "call" and len(node.children) == 2 and node.children[0].type == "identifier"
            and node.children[0].name == "globals" and not node.children[1].named_children())


def _module_text(node: Node) -> str:
    """The module of a `from ... import`, as written: `pkg.mod`, `.mod`, `..`."""
    if node.type == "relative_import":
        return "".join(child.name if child.type in ("dotted_name", "identifier") else
                       "..." if child.type == "ellipsis" else "." for child in node.children)
    return node.name


def _joined(module: str, name: str) -> str:
    return module + name if module.endswith(".") else f"{module}.{name}"


def _string_list(node: Node) -> Optional[List[str]]:
    """The strings of a list or tuple of string literals (`["a", "b"]`), else None."""
    if node.type not in ("list", "tuple", "parenthesized_expression"):
        return None
    items = [child for child in node.named_children() if child.type not in (",",)]
    if len(items) == 1 and items[0].type in ("testlist_comp", "exprlist", "pattern_list", "testlist_star_expr"):
        items = items[0].named_children()
    values = [_literal(item) for item in items]
    return None if any(value is None for value in values) else values


def _dotted(node: Node) -> bool:
    """Whether a node is a dotted name of plain names, `a.b` or `a.b.c` (not a call, a subscript or a bare name)."""
    if node.type != "attribute":
        return False
    parts = node.named_children()
    return all(part.type == "identifier" for part in parts[1:]) and (
        parts[0].type == "identifier" or _dotted(parts[0]))


def _literal(node: Node) -> Optional[str]:
    """The value of a plain string literal (no f-string, no implicit concatenation), else None."""
    if node.type != "string":           # parso gives an f-string and a concatenation other node types
        return None
    try:
        value = ast.literal_eval(node.name)
    except (ValueError, SyntaxError):
        return None
    return value if isinstance(value, str) else None


_TARGET_GROUPS = ("pattern_list", "tuple_pattern", "list_pattern", "tuple", "list", "parenthesized_expression",
                  "exprlist", "testlist_comp", "testlist_star_expr", "star_expr")


def _bound_identifiers(node: Node) -> Iterator[Node]:
    """Identifiers a binding target binds, through tuples, lists, parentheses and a starred name; an
    attribute or a subscript binds no name (its base is read)."""
    if node.type == "identifier":
        yield node
    elif node.type in _TARGET_GROUPS:
        for child in node.named_children():
            yield from _bound_identifiers(child)


def _declarations(block: Node) -> dict:
    """The names a function's own body declares `global` or `nonlocal` (not those of a function or class inside it)."""
    found: dict = {}
    stack = list(block.children)
    while stack:
        node = stack.pop()
        if node.type in ("function_definition", "class_definition", "lambda"):
            continue
        if node.type in ("global_statement", "nonlocal_statement"):
            how = "global" if node.type == "global_statement" else "nonlocal"
            found.update({child.name: how for child in node.children if child.type == "identifier"})
            continue
        stack.extend(node.children)
    return found


def _binding_sites(root: Node) -> Iterator[Node]:
    """The identifiers that bind a name without an assignment statement: a comprehension's or generator's
    loop targets (every `for` clause, nested or chained), a walrus target, a lambda's parameters, the
    target of `with ... as` and `except ... as`, and the names a `global` or `nonlocal` declares. None of
    them is a read: Jedi resolves a binding to itself, so a read there is a claim about nothing."""
    for node in _walk(root):
        kind, children = node.type, node.children
        if kind in ("sync_comp_for", "comp_for") and len(children) >= 2 and children[0].type == "for":
            yield from _bound_identifiers(children[1])
        elif kind == "namedexpr_test" and children and children[0].type == "identifier":
            yield children[0]
        elif kind == "lambda" and children:
            for param in children:
                if param.type == "param":
                    ident = next((c for c in param.children if c.type == "identifier"), None)
                    if ident is not None:
                        yield ident
                elif param.type == "identifier" and param is not children[-1]:
                    yield param            # `lambda x: ...`: parso may leave a lone parameter a bare name
        elif kind in ("with_item", "except_clause"):
            for i, child in enumerate(children[:-1]):
                if child.type == "as":
                    yield from _bound_identifiers(children[i + 1])
        elif kind in ("global_statement", "nonlocal_statement"):
            yield from (child for child in children if child.type == "identifier")


ANY_ATTRIBUTE = "*"     # the attribute a write records when its name is computed: it may be any attribute of the object


class Scopes:
    """What both walkers keep about the names each scope binds.

    - Which scope an assignment binds a name in (`owner`): its own, unless the function declares the name `global` (the
      module's) or `nonlocal` (the nearest enclosing function's that binds it), so `nonlocal fn; fn = other` is a second
      definition of the enclosing function's `fn`, not a new variable of the inner function.
    - For a computed attribute name: a write by a name that is not a string literal (`setattr(module, name, other)`)
      names its attribute by the value of `name` when that is provably one constant (a variable assigned one string
      literal and bound nowhere else in its scope), writes each of the strings when the name's one binding in its scope
      is a `for` over a literal tuple or list of strings (`for name in ("union", "copy"):`),
      and is a write of any attribute (`ANY_ATTRIBUTE`) otherwise. The writes
      wait in `pending` until the whole file is read, since a binding of the name may come after the call."""

    def __init__(self, module: str) -> None:
        self.module = module
        self.kinds = {module: "module"}       # scope -> module, function, class
        self.declared: dict = {}              # function scope -> {name: "global" | "nonlocal"}
        self.values: dict = {}                # (scope, name) -> the value of each binding: a string literal, else None
        self.unsafe: set = set()              # names bound somewhere by a form that is no assignment (walrus, with, except)
        self.pending: list = []               # (write, scope, name) for a write whose attribute is the value of `name`
        self.loops: dict = {}                 # (scope, name) -> the strings of its one binding by a `for` over literals

    def enter(self, scope: str, kind: str, declared: Optional[dict] = None) -> None:
        self.kinds[scope] = kind
        if declared:
            self.declared[scope] = declared

    def owner(self, scope: str, name: str) -> str:
        """The scope an assignment to `name` in `scope` binds it in."""
        how = self.declared.get(scope, {}).get(name)
        if how == "global":
            return self.module
        if how != "nonlocal":
            return scope
        nearest, at = None, self.parent(scope)
        while at is not None and at != self.module:
            if self.kinds.get(at) == "function":
                nearest = nearest or at
                if (at, name) in self.values or name in self.declared.get(at, {}):
                    return self.owner(at, name)
            at = self.parent(at)
        return nearest or scope

    def parent(self, scope: str) -> Optional[str]:
        return None if scope == self.module or "." not in scope else scope.rsplit(".", 1)[0]

    def bind(self, scope: str, name: str, value=None) -> str:
        """Record a binding of `name` written in `scope`; the scope it binds in is returned. `value` is the string literal
        it binds, None for anything else, or the list of strings a `for` over a literal tuple or list of them binds."""
        scope = self.owner(scope, name)
        if isinstance(value, list):
            self.loops[(scope, name)] = value
            value = None
        self.values.setdefault((scope, name), []).append(value)
        return scope

    def loop_constants(self, scope: str, name: str) -> Optional[List[str]]:
        """The strings `name` may hold where `scope` reads it when its one binding in the scope it is found in is a
        `for` over a literal tuple or list of strings, else None (looked up as `constant` looks it up)."""
        if name in self.unsafe:
            return None
        at: Optional[str] = scope
        while at is not None:
            if at == scope or self.kinds.get(at) != "class":
                values = self.values.get((at, name))
                if values is not None:
                    found = self.loops.get((at, name))
                    return list(dict.fromkeys(found)) if found and len(values) == 1 else None
            at = self.parent(at)
        return None

    def constant(self, scope: str, name: str) -> Optional[str]:
        """The one string `name` holds where `scope` reads it, or None. A name is looked up as Python looks it up: the
        scope itself, the enclosing functions (not a class body around them), the module."""
        if name in self.unsafe:
            return None
        at: Optional[str] = scope
        while at is not None:
            if at == scope or self.kinds.get(at) != "class":
                values = self.values.get((at, name))
                if values is not None:
                    return values[0] if len(values) == 1 and isinstance(values[0], str) else None
            at = self.parent(at)
        return None

    def attribute_by_name(self, write: "AttributeWrite", scope: str, name: str) -> None:
        self.pending.append((write, scope, name))

    def finish(self, writes: Optional[List["AttributeWrite"]] = None) -> None:
        """Name each pending write's attribute; a loop over literal strings writes each of them (the copies are added to
        `writes`)."""
        for write, scope, name in self.pending:
            value = self.constant(scope, name)
            looped = self.loop_constants(scope, name) if value is None and writes is not None else None
            if looped and all(item.isidentifier() for item in looped):
                write.attribute = looped[0]
                for item in looped[1:]:
                    writes.append(dataclasses.replace(write, attribute=item))
            else:
                write.attribute = value if value and value.isidentifier() else ANY_ATTRIBUTE
        self.pending = []


class Walker:
    def __init__(self, module: str) -> None:
        self.module = module
        self.out = FileSyntax(module, [], [], [], [], [], 0)
        self.binding_positions: set = set()    # (line, col) of identifiers that bind, not read
        self.skip_positions: set = set()       # identifiers that are neither binding nor read here
        self.scopes = Scopes(module)

    def walk(self, root: Node) -> FileSyntax:
        self._scope(root, self.module, in_class=False)
        for ident in _binding_sites(root):
            self.binding_positions.add((ident.line, ident.col))
            self.scopes.unsafe.add(ident.name)
        self.scopes.finish(self.out.writes)
        for node in _walk(root):
            if node.type == "ERROR":
                self.out.error_nodes += 1
        self._reads(root)
        return self.out

    # -- scopes: functions and classes nest; everything else belongs to the enclosing scope
    def _scope(self, node: Node, scope: str, in_class: bool) -> None:
        for child in node.children:
            self._statement(child, scope, in_class)

    def _statement(self, node: Node, scope: str, in_class: bool) -> None:
        kind = node.type
        if kind == "decorated_definition":
            definition = next((child for child in node.children
                               if child.type in ("function_definition", "class_definition")), None)
            name_node = next((child for child in definition.children if child.type == "identifier"), None) if definition else None
            for child in node.children:
                if child.type == "decorator" and name_node is not None:
                    expression = child.named_children()[0] if child.named_children() else None
                    if expression is not None and expression.type == "call":
                        expression = expression.children[0]      # @route("/x") is decorated by route
                    if expression is not None and expression.type == "attribute":
                        expression = expression.children[-1]
                    if expression is not None and expression.type == "identifier":
                        self.out.decorators.append(DecoratorSite(f"{scope}.{name_node.name}", expression.line, expression.col))
                self._statement(child, scope, in_class)
            return
        if kind == "function_definition":
            name_node = next(child for child in node.children if child.type == "identifier")
            qual = f"{scope}.{name_node.name}"
            self.out.definitions.append(Definition(qual, "method" if in_class else "function", name_node.line, name_node.col))
            self.scopes.bind(scope, name_node.name)
            block = next((child for child in node.children if child.type == "block"), None)
            self.scopes.enter(qual, "function", _declarations(block) if block is not None else None)
            self.binding_positions.add((name_node.line, name_node.col))
            for child in node.children:
                if child.type == "parameters":
                    self._parameters(child, qual)
                elif child.type == "block":
                    self._scope(child, qual, in_class=False)
                elif child.type not in ("identifier",):
                    self._expressions(child, scope)   # decorators, annotations, defaults read the outer scope
            return
        if kind == "class_definition":
            name_node = next(child for child in node.children if child.type == "identifier")
            qual = f"{scope}.{name_node.name}"
            self.out.definitions.append(Definition(qual, "class", name_node.line, name_node.col))
            self.scopes.bind(scope, name_node.name)
            self.scopes.enter(qual, "class")
            self.binding_positions.add((name_node.line, name_node.col))
            for child in node.children:
                if child.type == "block":
                    self._scope(child, qual, in_class=True)
                elif child.type == "argument_list":
                    for base in child.named_children():
                        named = base.children[-1] if base.type == "attribute" else base
                        if named.type == "identifier":
                            self.out.bases.append(ClassBase(qual, named.line, named.col))
                    self._expressions(child, scope)
            return
        if kind in ("import_statement", "import_from_statement"):
            self._import(node, scope)
            return
        if kind in ("assignment", "augmented_assignment"):
            self._assignment(node, scope)
            return
        if kind == "delete_statement":
            for target in node.named_children():
                for item in ([target] if target.type == "subscript" else target.named_children()):
                    if item.type == "subscript":
                        self._globals_subscript(item, scope)
        if kind in ("for_statement",):
            target = node.named_children()[0]
            items = node.named_children()[1] if len(node.named_children()) > 1 else None
            # `for name in ("a", "b"):` binds name to each string in turn (a computed attribute name may be one of them)
            strings = _string_list(items) if target.type == "identifier" and items is not None else None
            for ident in _identifiers(target):
                self._define_variable(ident, scope, strings)
            for child in node.children[1:]:
                self._statement(child, scope, in_class)
            return
        if kind in ("block", "expression_statement", "if_statement", "else_clause", "elif_clause", "while_statement",
                    "with_statement", "try_statement", "except_clause", "finally_clause", "return_statement",
                    "module"):
            for child in node.children:
                self._statement(child, scope, in_class)
            return
        self._expressions(node, scope)

    def _define_variable(self, ident: Node, scope: str, value: Optional[str] = None) -> None:
        owner = self.scopes.bind(scope, ident.name, value)       # `global` and `nonlocal` move it out of the function
        self.out.definitions.append(Definition(f"{owner}.{ident.name}", "variable", ident.line, ident.col))
        self.binding_positions.add((ident.line, ident.col))

    def _parameters(self, params: Node, func: str) -> None:
        for child in params.named_children():
            ident = child if child.type == "identifier" else next(
                (grand for grand in child.children if grand.type == "identifier"), None)
            if ident is None:
                continue
            self.out.definitions.append(Definition(f"{func}.{ident.name}", "parameter", ident.line, ident.col))
            self.scopes.bind(func, ident.name)
            self.binding_positions.add((ident.line, ident.col))
            for grand in child.children:
                if grand is not ident and grand.type not in ("identifier",):
                    self._expressions(grand, func.rsplit(".", 1)[0])   # defaults and annotations

    def _assignment(self, node: Node, scope: str) -> None:
        left = node.children[0]
        if left.type == "attribute":
            self._attribute_write(left, scope, node.line)
        elif left.type == "subscript":
            self._globals_subscript(left, scope)
            self._expressions(left, scope)
        else:
            if scope == self.module and left.type == "identifier" and left.name == "__all__":
                self.out.export(_string_list(node.children[-1]) if len(node.children) == 3 else None)
            # `name = "charge"` binds a string constant, which a computed attribute name may be
            value = _literal(node.children[2]) if (node.type == "assignment" and len(node.children) == 3
                                                   and left.type == "identifier") else None
            for ident in _identifiers(left):
                if node.type == "augmented_assignment":
                    self.scopes.bind(scope, ident.name)
                    continue          # x += 1 rebinds an existing name; the read is recorded below
                self._define_variable(ident, scope, value)
        for child in node.children[1:]:
            self._expressions(child, scope)
        if node.type == "augmented_assignment" and left.type == "identifier":
            pass                      # the identifier is also a read, left to _reads

    def _attribute_write(self, attr: Node, scope: str, line: int) -> None:
        parts = attr.named_children()
        base, attribute = parts[0], parts[-1]
        self.skip_positions.add((attribute.line, attribute.col))
        dotted = _dotted(base)
        binding = base if base.type == "identifier" else base.children[-1] if dotted else None
        self.out.writes.append(AttributeWrite(scope, attribute.name, binding.name if binding else None, line,
                                              binding.col if binding else None, binding_dotted=dotted))
        self._expressions(base, scope)

    def _globals_subscript(self, subscript: Node, scope: str) -> None:
        """`globals()["f"] = g` (or `del globals()["f"]`) binds the module's name `f` again: an attribute write of the
        module, as `setattr(module, "f", g)` is."""
        parts = subscript.children
        if len(parts) == 4 and _is_globals(parts[0]):
            self._globals_write(parts[2], scope, parts[0])

    def _globals_write(self, key: Optional[Node], scope: str, at: Node) -> None:
        """A write of the module's name `key` through `globals()` (`at`); a key that is not a string literal is followed
        as a computed attribute name is, and `key` None writes any name."""
        attribute = _literal(key) if key is not None else None
        if attribute is not None and not attribute.isidentifier():
            return
        write = AttributeWrite(scope, attribute or ANY_ATTRIBUTE, self.module, at.line, at.col, binding_target=self.module)
        self.out.writes.append(write)
        if attribute is None and key is not None and key.type == "identifier":
            self.scopes.attribute_by_name(write, scope, key.name)

    def _import(self, node: Node, scope: str) -> None:
        for ident in _walk(node):
            self.skip_positions.add((ident.line, ident.col))
        start = len(self.out.imports)
        self._import_sites(node, scope)
        for site in self.out.imports[start:]:
            site.scope = self.scopes.bind(scope, site.local_name)

    def _import_sites(self, node: Node, scope: str) -> None:
        if node.type == "import_statement":
            for child in node.named_children():
                if child.type == "aliased_import":
                    alias = child.children[-1]
                    self.out.imports.append(ImportSite(alias.name, alias.line, alias.col, source=child.children[0].name))
                elif child.type == "dotted_name":
                    first = child.children[0]   # `import a.b` binds `a`
                    self.out.imports.append(ImportSite(first.name, first.line, first.col, source=first.name))
            return
        # from x import a, b as c: the first named child is the module
        parts = node.named_children()
        module = _module_text(parts[0]) if parts else ""
        for child in parts[1:]:
            if child.type == "aliased_import":
                alias = child.children[-1]
                self.out.imports.append(ImportSite(alias.name, alias.line, alias.col,
                                                   source=_joined(module, child.children[0].name)))
            elif child.type == "dotted_name":
                last = child.children[-1]
                self.out.imports.append(ImportSite(last.name, last.line, last.col, source=_joined(module, child.name)))
            elif child.type == "wildcard_import":
                named = next((n for n in reversed(list(_walk(parts[0]))) if n.type == "identifier"), parts[0])
                self.out.stars.append(StarImport(scope, module, named.line, named.col))

    def _expressions(self, node: Node, scope: str) -> None:
        for sub in _walk(node):
            if sub.type == "call":
                self._call(sub, scope)
            elif sub.type == "lambda":
                pass

    def _call(self, call: Node, scope: str) -> None:
        func = call.children[0]
        if func.type == "identifier":
            self.out.calls.append(CallSite(scope, func.line, func.col, func.name, name_col=func.col))
        elif func.type == "attribute":
            last = func.children[-1]
            receiver = func.children[0]
            named = receiver.type == "identifier"
            through = (receiver.children[0].name if receiver.type == "call" and receiver.children
                       and receiver.children[0].type == "identifier" else None)
            ends = (receiver.children[-1] if receiver.type == "attribute" and receiver.children
                    else receiver.children[0] if through else receiver if named else None)
            chain = receiver
            while chain.type == "call" and chain.children and chain.children[0].type == "attribute" and chain.children[0].children:
                chain = chain.children[0].children[0]       # `a.b.f().g()` is read through `a.b`, the receiver of `f`
            owner = chain.children[0] if chain.type == "attribute" and chain.children else None
            owner_ends = (owner.children[-1] if owner is not None and owner.type == "attribute" and owner.children
                          else owner if owner is not None and owner.type == "identifier" else None)
            self.out.calls.append(CallSite(scope, last.line, last.col, func.name,
                                           receiver_col=receiver.col if named else None,
                                           receiver_line=receiver.line if named else None, receiver_callee=through,
                                           receiver_at=(ends.line, ends.col) if ends is not None else None,
                                           owner_at=(owner_ends.line, owner_ends.col) if owner_ends is not None else None))
            self.skip_positions.add((last.line, last.col))
        else:
            self.out.calls.append(CallSite(scope, call.line, None, func.name or func.type))
        self._patch(call, scope)

    def _patch(self, call: Node, scope: str) -> None:
        """A call that patches or removes an attribute by its name is an attribute write, as `module.f = other` is:
        `monkeypatch.setattr(module, "f", other)`, `monkeypatch.setattr("pkg.mod.f", other)`,
        `monkeypatch.delattr(module, "f")`, `monkeypatch.delattr("pkg.mod.f")`,
        `mock.patch("pkg.mod.f")` (a decorator or a context manager alike), `mock.patch.object(obj, "f")`,
        `mock.patch.multiple(target, a=..., b=...)`, `setattr(obj, "f", other)` and `delattr(obj, "f")`.
        The callee is recognized by how it is written, not resolved: the pytest fixture is a parameter Jedi
        cannot follow, and taking a call for a patch only ever makes a call it reaches less certain. An attribute
        name that is not a string literal is followed when it is provably one constant, and is any attribute
        (`ANY_ATTRIBUTE`) otherwise (`Scopes`); a dotted path that is not a string literal is not followed."""
        func, args = call.children[0], call.children[1] if len(call.children) > 1 else None
        if args is None or args.type != "argument_list":
            return
        positional = [c for c in args.children[1:-1] if c.type not in (",", "keyword_argument", "list_splat",
                                                                       "dictionary_splat")]
        last = func.children[-1] if func.type == "attribute" else func
        receiver = func.children[0] if func.type == "attribute" else None
        if last.type != "identifier":
            return
        receiver_last = receiver.children[-1] if receiver is not None and receiver.type == "attribute" else receiver
        if (scope == self.module and receiver is not None and receiver.type == "identifier" and receiver.name == "__all__"
                and last.name in ("append", "extend", "insert", "__iadd__")):
            item = positional[-1] if positional else None
            self.out.export(([_literal(item)] if _literal(item) is not None else None) if last.name in ("append", "insert")
                            else _string_list(item) if item is not None else None)
            return
        if receiver is not None and _is_globals(receiver) and last.name in GLOBALS_WRITERS:
            # globals().update(...), .setdefault("f", g), .pop("f"), .__setitem__("f", g): the module's names again
            keywords = [c for c in args.children[1:-1] if c.type == "keyword_argument" and c.name.isidentifier()]
            if last.name == "update" and keywords and not positional:
                for kw in keywords:
                    self._globals_write(_make("string", repr(kw.name), (kw.line, kw.col), (kw.line, kw.col)), scope,
                                        receiver.children[0])
            else:
                self._globals_write(positional[0] if positional and last.name != "update" else None, scope,
                                    receiver.children[0])
            return
        if last.name in ("setattr", "delattr") and positional and _literal(positional[0]) is not None and receiver is not None:
            self._patch_by_path(positional[0], scope)                       # monkeypatch.setattr/delattr("pkg.mod.f", ...)
        elif last.name in ("setattr", "delattr") and len(positional) >= 2:
            self._patch_object(positional[0], positional[1], positional[1].line, scope)
        elif last.name == "patch" and positional:
            self._patch_by_path(positional[0], scope)                       # patch("pkg.mod.f"), mock.patch(...)
        elif (last.name in PATCH_OBJECT_METHODS and len(positional) >= 2 and receiver_last is not None
              and receiver_last.type == "identifier" and receiver_last.name == "patch"):
            self._patch_object(positional[0], positional[1], positional[1].line, scope)
        elif last.name == "spy" and len(positional) >= 2:
            self._patch_object(positional[0], positional[1], positional[1].line, scope)    # mocker.spy(obj, "name") swaps it
        elif (last.name == "multiple" and positional and receiver_last is not None
              and receiver_last.type == "identifier" and receiver_last.name == "patch"):
            self._patch_multiple(positional[0], args, scope)                # patch.multiple(target, a=..., b=...)

    def _patch_by_path(self, path: Node, scope: str) -> None:
        text = _literal(path)
        if not text or "." not in text:
            return
        owner, attribute = text.rsplit(".", 1)
        if attribute.isidentifier() and all(part.isidentifier() for part in owner.split(".")):
            self.out.writes.append(AttributeWrite(scope, attribute, owner, path.line, path.col, binding_target=owner))

    def _patch_object(self, obj: Node, name, line: int, scope: str) -> None:
        """A patch of `obj`'s attribute `name`: a string literal names it, as does a keyword of `patch.multiple` (given as
        text); any other expression is followed when it is provably one constant, and is any attribute otherwise."""
        attribute = name if isinstance(name, str) or name is None else _literal(name)
        computed = attribute is None and name is not None and not isinstance(name, str)
        if computed:
            attribute = ANY_ATTRIBUTE
        elif not attribute or not attribute.isidentifier():
            return
        named = obj.children[-1] if obj.type == "attribute" else obj      # `pkg.mod` resolves at its last name
        if named.type == "identifier":
            write = AttributeWrite(scope, attribute, named.name, named.line, named.col)
        else:
            write = AttributeWrite(scope, attribute, None, line, None)
        self.out.writes.append(write)
        if computed and name.type == "identifier":
            self.scopes.attribute_by_name(write, scope, name.name)

    def _patch_multiple(self, target: Node, args: Node, scope: str) -> None:
        keywords = [c for c in args.children[1:-1] if c.type == "keyword_argument" and c.name.isidentifier()]
        owner = _literal(target)
        if owner is not None:
            if owner and all(part.isidentifier() for part in owner.split(".")):
                for kw in keywords:
                    self.out.writes.append(AttributeWrite(scope, kw.name, owner, target.line, target.col,
                                                          binding_target=owner))
        elif target.type not in ("fstring", "atom"):
            for kw in keywords:
                self._patch_object(target, kw.name, kw.line, scope)

    def _reads(self, root: Node) -> None:
        for node in _walk(root):
            if node.type != "identifier":
                continue
            if (node.line, node.col) in self.binding_positions or (node.line, node.col) in self.skip_positions:
                continue
            parent = node.parent
            if parent is not None and parent.type == "attribute" and parent.children[0] is not node:
                continue      # the attribute name in `x.y` is not a read of a variable named y
            if parent is not None and parent.type == "keyword_argument" and parent.children[0] is node:
                continue
            self.out.reads.append(Read(node.name, node.line, node.col))
