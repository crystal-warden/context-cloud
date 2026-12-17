"""The `contextcloud` command: what a person types, over the code that is already here.

    contextcloud index <repo> [--python PATH]        build or refresh the index of a Python repository
    contextcloud status                              what is indexed, its size, and when
    contextcloud calls <function>                    callers and callees, each certain, likely or unknown
    contextcloud reaches <function> --protected ...  does it reach any protected function: no, certain, likely, unknown
                                                     (--overlay PATH=FILE answers as if that file held the text in FILE, nothing written)
    contextcloud between <A> <B>                     the calls and imports that cross between two modules or packages
    contextcloud outline <module|package|file>       what it defines, by file and line
    contextcloud why <file:line>                     the witness for one call
    contextcloud unknowns [--top N]                  the unknown calls, grouped by reason
    contextcloud audit <repo> [index.sqlite]         record scip-python's answers as evidence and report contested calls
    contextcloud formats <repo> [index.sqlite]       check C producers and Python readers of text lines
    contextcloud serve-mcp                           the MCP server (stdio), for Claude Code and other clients

Nothing here is new analysis. `index` is `Indexer.index_all`, `calls` and `reaches` read `ValueFlow.graph` and
`ValueFlow.path`, `why` is `witness.witness` (and `witness.value_witness` for a call through a value), `serve-mcp` is
`mcp_server.build_server`. The only code of its own is the choosing of an index file, the naming of a function by its
last words, and plain text output: names without the package prefix the repository shares, aligned columns, colour by certainty on a
terminal, and `--long` (full output) and `--json` (one object, docs/cli-json.md) on every command but serve-mcp.

The index is one SQLite file: `--index PATH`, else `$CONTEXTCLOUD_INDEX`, else `./.contextcloud/index.sqlite`.
Exit status: 0 answered, 1 nothing found at that place, 2 the command could not run (no index, an ambiguous name),
3 `why` on a call that is not certain.
"""
from __future__ import annotations

import argparse
import functools
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import textwrap
import time
from collections import Counter, defaultdict
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from contextcloud import sourcetext
from contextcloud import reach_witness
from contextcloud import receiver_origin
from contextcloud.certainty import CERTAIN, LIKELY, NAMES, UNKNOWN

DEFAULT_INDEX = Path(".contextcloud") / "index.sqlite"

# One plain sentence for every reason a call is not certain: the call graph's certification rules (store.RULES, the
# first token of an edge's note), then value flow's (certainty.REASONS), then the two cases that carry no rule.
# Root-level files that configure the repository's tooling, not its code: they never stop the shared prefix being dropped.
_ROOT_TOOLING = frozenset(("setup", "conftest", "noxfile", "fabfile", "tasks", "dodo", "versioneer"))

REASON_TEXT = {
    "unresolved": "The resolver found no definition for the call, so what it runs is not known.",
    "candidates": "The resolver found several definitions the call could mean and cannot say which runs.",
    "rebound": "The name is defined more than once in the project, so the call may run any of the definitions.",
    "patched": "Some code assigns to or patches this name elsewhere (often in tests), so the call may run a replacement.",
    "unbound": "The name is bound only by a star import, which does not actually provide it.",
    "returned": "The called object is the return value of another function, which may hand back something else.",
    "overridable": "The object's class is only declared, and subclasses override the method, so any override may run.",
    "parameter": "The call goes through a parameter, so it runs whatever the caller passed in.",
    "descriptor": "The call goes through a descriptor (a property or classmethod), whose own code is not followed.",
    "loaded": "The value may come from code loaded by name at run time.",
    "protocol": "The call is made through a protocol or abstract interface, and the concrete method that runs is not known.",
    "interface": "The resolver named an abstract interface method, and the object's own class runs its own method.",
    "receiver": ("The object the method is called on may not be the one the text suggests: its name is bound again later in a "
                 "loop or in an enclosing function, or it is a position, slice or pick of a container that changes."),
    "compiled": "The resolver named a class from a compiled module that the running program may replace by its Python twin.",
    "synthetic": ("The method has no source a program runs to follow: the language generates it (a dataclass or named "
                  "tuple), or it was found only in a type stub and the installed code it stands for could not be checked."),
    "declared": "The target is known only from a type declaration, not from code, and the real class may differ.",
    "shadowed": "A module of this repository has the same top-level name as an installed package, so the program may "
                "import either; index with --python set to an environment that does not hold that package.",
    "stale": "The installed package this call resolves into changed since it was read; index again.",
    "outside_code": "The value comes from, or was handed to, code outside the project, which may call or replace it.",
    "computed_attribute": "A getattr or setattr with a computed name may supply or replace the value.",
    "unpacking": "The value passes through *args or **kwargs, which are not followed.",
    "computed_index": "The value is read from a container at an index that is not a constant.",
    "rebound_global": "A module name or attribute that holds the value is reassigned elsewhere.",
    "eval_exec": "eval, exec, locals(), vars() or globals() in scope may change what the name holds.",
    "uncertified_edge": "The value arrives through a call the index could not certify.",
    "attribute_elsewhere": "An attribute of self that holds the value is also stored from outside its class.",
    "class_value": "A class, or an instance of one, may be what is called, so its constructor or __call__ may run.",
    "not_followed": "The value flows through something the analysis does not follow (an iteration, another object's attribute).",
    "container_stores": "The value is read from a container at a constant index that has more than one store.",
    "engine_disagreement": ("Another engine resolved a call in the reach to a different target inside the repository, and "
                            "the reach widened at that target may run protected code."),
    "function_value": "A function in the reach hands on, as a value, a function that is or reaches protected code, and "
                      "outside code or a call the index cannot follow may run it.",
    "unread_file": "A file of the reach could not be read to see which functions it hands on as values.",
    "special_method": "Protected code may run this function without naming it, as a special method (an operator, a "
                      "format, a truth test, a with, an iteration, a constructor) or as a decorated function or its "
                      "decorator.",
    "outside_call": "A call in the reach hands a value to code outside the project that is not known to run only "
                    "special methods and the functions it is handed, so it may run any method of that value.",
    "dynamic_code": "The project reaches a function by reflection or runs code from a string (exec, eval, a computed "
                    "getattr, globals, __dict__, inspect), so any function may be run under any name.",
    "unnamed_call": "A call in the protected set's reach could not be resolved and is not tied to outside code. Python "
                    "can bind any name to a function in ways the index cannot see, so it may run any function.",
    "unsupported_construct": "A project file holds a node of a kind the walk has no rule for (`construct` names it), "
                             "so what it may run cannot be bounded.",
    "module_import": "A function of the reach imports a project module, and the first import runs that module's top "
                     "level code.",
    "name_lookup": "A call looks its function up by name on an object or a module, which may be of another class than "
                   "the one the code names (built by __new__ or a metaclass, its class or bases changed, a wrong "
                   "annotation or cast) or replaced (sys.modules), so it may run any function of that name.",
    "signal_send": "The call sends a signal, and Django runs each receiver connected to it, for the sender the call "
                   "names, so which receivers run is decided when the signal is sent.",
}

# Every call site with its certainty: the call graph's resolution, replaced by value flow's own answer where value flow
# answers (a call through a value the call graph did not certify; the same rule as ValueFlow.graph).
_SITES = ("SELECT e.file, e.line, e.col, e.subject, e.name, e.resolution, e.note, e.candidates, e.target,"
          " (SELECT v.certainty FROM value_calls v WHERE v.tier = 'saved' AND v.file = e.file AND v.name_line = e.line"
          "  AND v.name_col = e.col AND (v.cc_resolution IS NULL OR v.cc_resolution <> 'semantic') LIMIT 1),"
          " (SELECT v.reason FROM value_calls v WHERE v.tier = 'saved' AND v.file = e.file AND v.name_line = e.line"
          "  AND v.name_col = e.col AND (v.cc_resolution IS NULL OR v.cc_resolution <> 'semantic') LIMIT 1),"
          " (SELECT v.line || ':' || v.col FROM value_calls v WHERE v.tier = 'saved' AND v.file = e.file"
          "  AND v.name_line = e.line AND v.name_col = e.col AND (v.cc_resolution IS NULL OR v.cc_resolution <> 'semantic')"
          "  LIMIT 1)"
          " FROM edges e WHERE e.kind = 'calls' AND e.tier = 'saved'")


def _site(row) -> Dict:
    file, line, col, subject, name, resolution, note, candidates, target, vcert, vreason, vplace = row
    by_graph = {"semantic": "certain", "heuristic": "likely"}.get(resolution, "unknown")
    certainty = vcert or by_graph
    rule = note.split(":", 1)[0] if note else None
    graph_reason = rule or ("candidates" if resolution == "heuristic" else "unresolved")
    reason = graph_reason if vreason in (None, "uncertified_edge") else vreason
    return {"file": file, "line": line, "col": col, "caller": subject, "name": name, "certainty": certainty,
            "reason": None if certainty == "certain" else reason, "by": "value flow" if vcert else "call graph",
            "value_place": f"{file}:{vplace}" if vplace else None, "has_candidates": candidates not in (None, "[]", ""),
            "target": target, "candidates": candidates,
            "text": f"{note or ''} {candidates or ''} {target or ''}"}


def _sites(db, where: str = "", params: tuple = ()) -> List[Dict]:
    return [_site(r) for r in db.execute(_SITES + where, params)]


def _receiver_origin(v: "View", site: Dict) -> Optional[Dict]:
    """The unannotated parameter an unresolved call's receiver comes from, when it does (receiver_origin decides). The
    verdict of the call is never changed by this, only how it is explained."""
    if site["certainty"] != "unknown" or site["reason"] != "unresolved":
        return None
    return receiver_origin.unannotated_parameter(v.repo, site["file"], site["line"], site["col"], site["caller"])


def _origin_at(v: "View", db, file: str, line: int, col: Optional[int]) -> Optional[Dict]:
    """The unannotated parameter the unresolved call at `file:line:col` takes its receiver from, when it does."""
    rows = _sites(db, " AND e.file = ? AND e.line = ? AND e.col IS ?", (file, line, col))
    return next((o for o in (_receiver_origin(v, row) for row in rows) if o), None)


# -- how the answer looks ------------------------------------------------------------------------------------------------

def _is_tty() -> bool:
    return sys.stdout.isatty()


def _terminal_width() -> int:
    """The terminal's width; 100 when output is not a terminal (COLUMNS, when set, still says how wide to wrap)."""
    if _is_tty():
        return max(20, shutil.get_terminal_size((100, 24)).columns)
    try:
        return max(20, int(os.environ["COLUMNS"]))
    except (KeyError, ValueError):
        return 100


_SGR = {"certain": "32", "likely": "33", "unknown": "31", "protected": "1"}


class View:
    """How one command prints: colour (a terminal only, never with NO_COLOR or --no-color), the width to wrap to, whether
    it is --long (full dotted names, columns and witnesses), and the names of this repository shortened by the package
    prefix every module of it shares."""

    def __init__(self, args):
        self.long = bool(getattr(args, "long", False))
        self.json = bool(getattr(args, "json", False))
        self.color = (not self.json and not getattr(args, "no_color", False) and not os.environ.get("NO_COLOR")
                      and _is_tty())
        self.width = _terminal_width()
        self.repo: Optional[str] = None
        self.modules: set = set()
        self.prefix = ""
        self.file_prefix = ""

    # -- the repository's names
    def bind(self, db) -> None:
        self.repo = _meta(db, "cli:repo")
        weight: Counter = Counter()
        shortest: Dict[str, str] = {}
        for file, symbol in db.execute("SELECT file, symbol FROM symbols WHERE tier = 'saved' AND symbol_kind IN"
                                       " ('function', 'method', 'class')"):
            weight[file] += 1
            if file not in shortest or len(symbol) < len(shortest[file]):
                shortest[file] = symbol
        module_of: Dict[str, str] = {}
        for file, symbol in shortest.items():
            parts = file[:-3].split("/") if file.endswith(".py") else file.split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            for i in range(len(parts)):
                candidate = ".".join(parts[i:])
                if symbol.startswith(candidate + "."):
                    module_of[file] = candidate
                    self.modules.add(candidate)
                    break
        # The prefix to drop is the one shared by the package that holds most of the code (the tests and docs of a
        # repository sit beside it and keep their names whole).
        groups: Dict[str, int] = Counter()
        for file, module in module_of.items():
            if not re.match(r"(?i)(tests?|testing|docs?|examples?|benchmarks?|scripts?|tools?)$", module.split(".")[0]):
                groups[module.split(".")[0]] += weight[file]
        if not groups:
            for file, module in module_of.items():
                groups[module.split(".")[0]] += weight[file]
        if not groups:
            return
        # A repository of several packages or scripts (a Django project beside its apps and manage.py) keeps every name
        # whole: dropping the biggest one's prefix would leave learning_logs/urls.py printed as urls.py beside
        # ll_project/urls.py, and its views module as plain views.
        if len([g for g in groups if g not in _ROOT_TOOLING]) > 1:
            return
        top = max(groups, key=lambda g: (groups[g], g))
        mine = [(f, m) for f, m in module_of.items() if m.split(".")[0] == top]
        shared: List[str] = []
        for column in zip(*[m.split(".") for _, m in mine]):
            if len(set(column)) != 1:
                break
            shared.append(column[0])
        self.prefix = ".".join(shared[:min(len(m.split(".")) for _, m in mine) - 1])     # a module keeps its own name
        common: List[str] = []
        for column in zip(*[f.split("/")[:-1] for f, _ in mine]):
            if len(set(column)) != 1:
                break
            common.append(column[0])
        self.file_prefix = "/".join(common) + "/" if common else ""

    def split(self, name: str) -> Tuple[str, str]:
        """(module, the rest) of a name of this repository, the shared prefix dropped from the module. A name outside
        the repository comes back whole, with no module."""
        parts = name.split(".")
        for i in range(len(parts) - 1, 0, -1):
            module = ".".join(parts[:i])
            if module in self.modules:
                rest = ".".join(parts[i:])
                if self.prefix and (module == self.prefix or module.startswith(self.prefix + ".")):
                    module = module[len(self.prefix) + 1:]
                return module, rest
        return "", name

    def inside(self, name: str) -> bool:
        return self.split(name) != ("", name)

    def short(self, name: str) -> str:
        """A dotted name without the shared package prefix (the whole name with --long)."""
        if self.long or not self.prefix:
            return name
        return name[len(self.prefix) + 1:] if name.startswith(self.prefix + ".") else name

    def file(self, file: str) -> str:
        if self.long or not self.file_prefix:
            return file
        return file[len(self.file_prefix):] if file.startswith(self.file_prefix) else file

    # -- colour and links
    def paint(self, text: str, kind: str) -> str:
        code = _SGR.get(kind)
        return f"\x1b[{code}m{text}\x1b[0m" if self.color and code and text else text

    def place(self, file: str, line: int, col: Optional[int] = None, bare: bool = False) -> Tuple[str, str]:
        """(plain, styled): file:line (file:line:col with --long, and just the line when `bare`); the styled one is an
        OSC 8 link when colour is on."""
        plain = ("" if bare else f"{self.file(file)}:") + f"{line}" + (f":{col}" if self.long and col is not None else "")
        if not self.color:
            return plain, plain
        base = Path(self.repo) if self.repo else Path.cwd()
        uri = (base / file).absolute().as_uri()
        return plain, f"\x1b]8;;{uri}\x1b\\{plain}\x1b]8;;\x1b\\"

    def at(self, at: str) -> Tuple[str, str]:
        file, line, col = _parse_at(at)
        return self.place(file, line, col)

    # -- text
    def say(self, text: str = "") -> None:
        print(text)

    def wrap(self, text: str, indent: int = 2, hang: Optional[int] = None, long_words: bool = False) -> str:
        return textwrap.fill(text, width=self.width, initial_indent=" " * indent,
                             subsequent_indent=" " * (indent if hang is None else hang), break_long_words=long_words,
                             break_on_hyphens=False)

    def table(self, rows: List[Dict], indent: int = 2) -> None:
        """Rows of lead | name | certainty | places | tail, each column aligned to its widest cell. A row too wide for the
        terminal puts its certainty and places on a second line under the name."""
        lead_w = max((len(r["lead"]) for r in rows), default=0)
        name_w = max((len(r["name"]) for r in rows), default=0)
        cert_w = max((len(r["cert"]) for r in rows if r.get("places")), default=0) or \
            max((len(r["cert"]) for r in rows), default=0)
        pad = " " * indent
        for r in rows:
            lead = (r["lead"].ljust(lead_w) + "  ") if lead_w else ""
            cert = self.paint(r["cert"], r.get("kind", "")) + " " * max(cert_w - len(r["cert"]), 0)
            places = r.get("places") or []
            plain_places = ", ".join(p for p, _ in places) + (r.get("more") or "")
            tail = r.get("tail", "")
            plain = f"{pad}{lead}{r['name'].ljust(name_w)}  {' ' * cert_w}  {plain_places}{tail}"
            if len(plain) <= self.width:
                styled_places = ", ".join(s for _, s in places) + (r.get("more") or "")
                self.say(f"{pad}{lead}{r['name'].ljust(name_w)}  {cert}  {styled_places}{tail}".rstrip())
            else:
                under = indent + len(lead) + 2
                room = self.width - indent - len(lead)
                if len(r["name"]) + 2 + cert_w <= room:
                    self.say(f"{pad}{lead}{r['name']}  {cert}".rstrip())
                else:
                    first = textwrap.wrap(r["name"], width=max(room, 10), break_long_words=True,
                                          break_on_hyphens=False) or [""]
                    self.say(f"{pad}{lead}{first[0]}")
                    for more in first[1:]:
                        self.say(f"{pad}{' ' * len(lead)}{more}")
                    self.say(f"{' ' * under}{cert}")
                self._pack(places, r.get("more") or "", tail, under)
            for text in r.get("after", ()):
                blank = " " * (indent + len(lead) + 2)
                self.say(textwrap.fill(text, width=self.width, initial_indent=blank, subsequent_indent=blank + "     ",
                                       break_long_words=False, break_on_hyphens=False))

    def _pack(self, places, more: str, tail: str, indent: int) -> None:
        """Places packed into lines no wider than the terminal."""
        items = [(p, s) for p, s in places] + ([(more.strip(), more.strip())] if more else []) + \
                ([(tail.strip(), tail.strip())] if tail.strip() else [])
        line_plain, line_styled = "", ""
        for plain, styled in items:
            sep = ", " if line_plain and not plain.startswith(("and ", "[", "←", "(")) else (" " if line_plain else "")
            if line_plain and indent + len(line_plain) + len(sep) + len(plain) > self.width:
                self.say(" " * indent + line_styled)
                line_plain, line_styled, sep = "", "", ""
            line_plain += sep + plain
            line_styled += sep + styled
        if line_plain:
            self.say(" " * indent + line_styled)


def _explain(reason: Optional[str], note: Optional[str], call: Optional[str]) -> str:
    """One plain sentence for a reason. An override that the call graph named is said with its own names."""
    if reason == "overridable" and note:
        raw = re.search(r"raw ([\w.]+)", note)
        over = re.search(r"overridden by (.+)$", note)
        if raw and over and "." in raw.group(1):
            owner, method = raw.group(1).rsplit(".", 1)
            count = len([o for o in over.group(1).split(", ") if o.strip()])
            receiver = (call or "").rsplit(".", 1)[0] if call and "." in call else (call or "the receiver")
            return (f"{receiver} is declared as {owner.rsplit('.', 1)[-1]}; {count} subclass{'es' if count != 1 else ''} "
                    f"override{'' if count != 1 else 's'} {method}, so {'any of them' if count != 1 else 'it'} may run.")
    if reason == "synthetic" and note:
        stub = re.search(r"raw ([\w.]+); ([\w.]+) is defined only in a stub", note)
        if stub and "." in stub.group(1):
            method = stub.group(1).rsplit(".", 1)[1]
            near = re.search(r"the workspace's ([\w.]+) is the nearest definition", note)
            return (f"{method} was found only in a type stub, as {stub.group(1)}, and the installed code that runs "
                    "could not be checked against it" + (f"; the nearest definition here is {near.group(1)}." if near
                                                         else "."))
    return REASON_TEXT.get(reason or "", "")


def _witness_place(v: View, place: Dict) -> str:
    return v.place(place["file"], place["line"], place["col"])[0]


def _direct_use(v: View, function: str, names: List[str], direct: List[Dict], witness: Optional[Dict],
                reason: Optional[str]) -> None:
    """Where the function asked about uses the protected set itself, before the unknown that is a separate fact."""
    name = v.short(function)
    protected = v.short(names[0]) if len(names) == 1 else f"the {len(names)} protected names"
    if direct:
        v.say(v.wrap(f"{name} uses {protected} directly: " + "; ".join(
            f"{_witness_place(v, d)} {d['text'] or d['what']}" for d in direct[:3]) +
            (f" and {len(direct) - 3} more" if len(direct) > 3 else ""), 0, 4))
    else:
        source = (f"{v.short(witness['function'])}, which {'hands on a value' if witness['reason'] == 'function_value' else 'may run without being named'}"
                  if witness else (reason or "a walk that cannot be bounded"))
        v.say(v.wrap(f"{name} does not name or call {protected}; the unknown comes from {source}.", 0, 4))
    v.say()


def _because(v: View, certainty: str, reason: Optional[str], note: Optional[str], call: Optional[str],
             fallback: str = "", witness: Optional[Dict] = None, text: Optional[str] = None) -> None:
    """The `unknown because` block: the reason, one sentence, and the raw detail with --long. A forward witness makes
    the sentence name what the walk found, and --long lists it."""
    v.say(f"  {v.paint(certainty, certainty)} because  {reason or fallback}")
    sentence = (reach_witness.sentence(witness, v.short, lambda p: _witness_place(v, p)) if witness else
                text or _explain(reason, note, call))
    if sentence:
        v.say(v.wrap(sentence + ("" if v.long else "   (--long for the full witness)"), 4))
    elif not v.long and not reason:
        pass
    if v.long and witness:
        for line in reach_witness.long_lines(witness, v.short, lambda p: _witness_place(v, p)):
            v.say(v.wrap(line, 4, 6))
    if v.long and note:
        v.say(v.wrap(f"detail: {note}", 4, 12))


def _emit(obj: Dict) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _parse_at(at: str) -> Tuple[str, int, Optional[int]]:
    """(file, line, col) from `file:line:col` or `file:line` (`col` is None when absent or `'None'`)."""
    parts = at.rsplit(":", 2)
    if len(parts) == 3 and parts[1].isdigit():
        return parts[0], int(parts[1]), int(parts[2]) if parts[2].isdigit() else None
    file, line = at.rsplit(":", 1)
    return file, int(line), None


def _split_at(at: str) -> Dict:
    file, line, col = _parse_at(at)
    return {"file": file, "line": line, "col": col}


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


# -- the index file -----------------------------------------------------------------------------------------------------

def _index_path(args) -> Path:
    return Path(args.index or os.environ.get("CONTEXTCLOUD_INDEX") or DEFAULT_INDEX)


def _open(args, certifies: bool = False):
    """The store of an index that exists, for a command that only reads, so the index is never written (None, with a message,
    when it does not exist, or cannot be read). A command that certifies a call is given a copy in memory it may write, which
    is never saved back (`why` takes one only when the stored answers are not current). `_read_guarded` sets `read_from_copy`
    on the second try of a command, and every store opened is listed in `stores_read` for it to check afterwards."""
    path = _index_path(args)
    if not path.is_file():
        print(f"no index at {path}: run `contextcloud index <repo>` first, or give --index", file=sys.stderr)
        return None
    from contextcloud.store import IndexChanging, Store
    try:
        store = Store.overlay_copy(path) if certifies else Store.read_only(path, copy=getattr(args, "read_from_copy", False))
    except IndexChanging as error:
        print(error, file=sys.stderr)
        return None
    except sqlite3.DatabaseError as error:
        print(f"the index at {path} cannot be read ({type(error).__name__}: {error})", file=sys.stderr)
        return None
    getattr(args, "stores_read", []).append(store)
    hook = getattr(args, "after_open", None)
    if hook is not None:
        hook()
    return store


def _read_guarded(command, args, after_open=None) -> int:
    """Run a command that only reads the index so that it never answers from a torn read. The index is read through a
    connection that takes no lock (`Store.read_only`), and a writer (the watcher, the server's `save`, `contextcloud
    index`) may commit while the command reads. So the command's output is held back, and when the index's signature moved
    by the time the command is done, or SQLite reported the file damaged while it read, the output is thrown away and the
    command runs once more from a copy of the index that was made whole (`Store._memory_copy`, which refuses to answer
    from a copy it cannot make consistent). This is the one place that check and retry live. `after_open` is a hook the
    tests use to change the index between the open and the end of the reads."""
    from contextcloud.store import IndexChanging
    for copy in (False, True):
        args.read_from_copy, args.stores_read, args.after_open = copy, [], after_open
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = command(args)
            settled = all(store.unchanged() for store in args.stores_read)
        except IndexChanging as error:
            print(error, file=sys.stderr)
            return 2
        except sqlite3.DatabaseError:
            if copy or all(store.unchanged() for store in args.stores_read):
                raise                       # the index is damaged, not being written
            settled = False
        if settled:
            sys.stdout.write(out.getvalue())
            sys.stderr.write(err.getvalue())
            return code
        after_open = None
        for store in args.stores_read:
            try:
                store.close()
            except sqlite3.Error:
                pass
    raise AssertionError("a copy in memory is always unchanged")


READ_COMMANDS = ("cmd_status", "cmd_calls", "cmd_reaches", "cmd_contracts", "cmd_between", "cmd_outline", "cmd_why",
                 "cmd_unknowns")


def _meta(db, key: str) -> Optional[str]:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _functions(db) -> set:
    return {s for (s,) in db.execute("SELECT symbol FROM symbols WHERE tier = 'saved' AND symbol_kind IN"
                                     " ('function', 'method', 'class')")}


def _find(db, text: str) -> Tuple[Optional[str], List[str]]:
    """A function, method or class named by as much of its dotted name as a person types: the whole name, else the
    one that ends with the words given, else the one that contains them. (name, the matches when there is not one)."""
    names = _functions(db)
    if text in names:
        return text, []
    for found in ([n for n in names if n.endswith("." + text)], [n for n in names if text in n]):
        if len(found) == 1:
            return found[0], []
        if found:
            return None, sorted(found)
    return None, []


def _resolve(db, text: str, what: str = "function") -> Optional[str]:
    name, several = _find(db, text)
    if name:
        return name
    if several:
        print(f"{text!r} names {len(several)} {what}s here, so say more of the name:", file=sys.stderr)
        for s in several[:12]:
            print(f"  {s}", file=sys.stderr)
        if len(several) > 12:
            print(f"  ... and {len(several) - 12} more", file=sys.stderr)
    else:
        print(f"no {what} named {text!r} in the index (use the dotted name, e.g. package.module.Class.method)", file=sys.stderr)
    return None


def _file_name(db, text: str) -> str:
    """A file as the index spells it (relative to the repository), from a path that may be absolute."""
    repo = _meta(db, "cli:repo")
    if repo and os.path.isabs(text):
        try:
            return str(Path(text).resolve().relative_to(repo))
        except ValueError:
            pass
    return text[2:] if text.startswith("./") else text



# -- index ------------------------------------------------------------------------------------------------------------------

def _calls_line(v: View, counts) -> str:
    total = sum(counts.values())
    return (f"{total:,}  " + "  ".join(v.paint(f"{k} {counts[k]:,}", k) for k in ("certain", "likely", "unknown")))


def cmd_index(args) -> int:
    from contextcloud.indexer import Indexer
    from contextcloud.store import Store
    v: View = args.view
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"{repo} is not a directory", file=sys.stderr)
        return 2
    path = _index_path(args)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(path)
    before = dict(store.db.execute("SELECT file, sha256 FROM files WHERE tier = 'saved'").fetchall())
    started = time.perf_counter()
    report = Indexer(repo, store, environment_path=args.python).index_all()
    seconds = time.perf_counter() - started
    store.db.execute("INSERT OR REPLACE INTO meta VALUES ('cli:repo', ?)", (str(repo),))
    store.db.execute("INSERT OR REPLACE INTO meta VALUES ('cli:python', ?)", (args.python or sys.executable,))
    store.db.commit()
    after = dict(store.db.execute("SELECT file, sha256 FROM files WHERE tier = 'saved'").fetchall())
    new = sum(1 for f, h in after.items() if before.get(f) != h)
    removed = len(set(before) - set(after))
    sites = _sites(store.db)
    counts = Counter(s["certainty"] for s in sites)
    shadowed = sum(1 for s in sites if s["reason"] == "shadowed")
    if v.json:
        _emit({"command": "index", "repository": str(repo), "index": str(path.resolve()), "bytes": path.stat().st_size,
               "seconds": round(seconds, 3), "files": len(after), "new_or_changed": new, "removed": removed,
               "calls": {"total": sum(counts.values()), "certain": counts["certain"], "likely": counts["likely"],
                         "unknown": counts["unknown"]}, "shadowed": shadowed})
        store.close()
        return 0
    v.say(f"indexed {repo}")
    v.say(f"  {_plural(len(after), 'file')}: {new} new or changed since the last index, {removed} removed")
    v.say(v.wrap(f"stored in {path.resolve()} ({path.stat().st_size / 1e6:.1f} MB)", 2, 4))
    v.say(f"  took {seconds:.1f} s")
    v.say(f"  calls: {_calls_line(v, counts)}")
    if shadowed:
        v.say(v.wrap(f"note: {shadowed:,} of the unknown calls are `shadowed`: the environment has an installed copy of a "
                     f"package this repository also contains. Index again with --python PATH to an interpreter whose "
                     f"environment does not.", 2, 8))
    store.close()
    return 0


# -- status ------------------------------------------------------------------------------------------------------------------

def cmd_status(args) -> int:
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    db, path = store.db, _index_path(args)
    last = db.execute("SELECT revision, created_at, note FROM revisions WHERE tier = 'saved' ORDER BY revision DESC"
                      " LIMIT 1").fetchone()
    if last is None:
        if v.json:
            _emit({"command": "status", "index": str(path.resolve()), "empty": True})
        else:
            v.say(f"{path.resolve()} is empty: run `contextcloud index <repo>`")
        return 0
    files = db.execute("SELECT count(*) FROM files WHERE tier = 'saved'").fetchone()[0]
    functions = db.execute("SELECT count(*) FROM symbols WHERE tier = 'saved' AND symbol_kind IN ('function', 'method')").fetchone()[0]
    classes = db.execute("SELECT count(*) FROM symbols WHERE tier = 'saved' AND symbol_kind = 'class'").fetchone()[0]
    counts = Counter(s["certainty"] for s in _sites(db))
    total = sum(counts.values())
    flow = _meta(db, "value_flow:saved")
    flow_calls = json.loads(flow).get("calls", 0) if flow else None
    repo, python = _meta(db, "cli:repo"), _meta(db, "cli:python")
    if v.json:
        _emit({"command": "status", "index": str(path.resolve()), "bytes": path.stat().st_size, "empty": False,
               "repository": repo, "revision": last[0], "indexed_at": last[1], "indexed_how": last[2], "files": files,
               "functions": functions, "classes": classes,
               "calls": {"total": total, "certain": counts["certain"], "likely": counts["likely"],
                         "unknown": counts["unknown"]}, "value_flow_calls": flow_calls, "python": python})
        store.close()
        return 0
    v.say(f"index        {path.resolve()} ({path.stat().st_size / 1e6:.1f} MB)")
    v.say(f"repository   {repo or '(not recorded: indexed by another command)'}")
    v.say(f"indexed      revision {last[0]}, {last[1]} UTC ({last[2]})")
    v.say(f"contents     {_plural(files, 'file')}, {_plural(functions, 'function')} and methods, {classes:,} class{'' if classes == 1 else 'es'}")
    v.say(f"calls        {total:,}: " + ", ".join(v.paint(f"{k} {counts[k]:,}", k) for k in ("certain", "likely", "unknown")))
    if flow_calls is not None:
        v.say(f"value flow   {flow_calls:,} calls through a value")
    v.say(f"python       {python or '(not recorded)'}")
    store.close()
    return 0


# -- calls ------------------------------------------------------------------------------------------------------------------

def _graph(db):
    from contextcloud.valueflow import ValueFlow
    flow = ValueFlow(db)
    return flow, flow.graph()


# How a reach edge that no call names comes to be, and the reason it gives when it is the weakest edge of a path.
_EDGE_REASONS = {"module import": "module_import", "name lookup": "name_lookup", "signal send": "signal_send"}


def _use(db, held: Optional[Dict]) -> None:
    """Make the walks on `db` use the contract statements `held` (those that hold, contextcloud/contracts.py). Under
    test_roots every row of a test file is hidden from this connection, so no walk sees a test symbol, call, store,
    text or value. Idempotent."""
    if held and "test_roots" in held:
        from contextcloud import contracts
        contracts.apply(db, held["test_roots"]["test_files"])


def _reach_graph(db, held: Optional[Dict] = None):
    """The call graph `reaches` walks: `_graph`'s, with what a scope runs that no call names. An import of a project
    module runs that module's top level code (at `unknown`, since it runs only the first time), and a class statement
    runs the class's body (contextcloud/implicit.py `import_runs`), a `Model.objects.get` runs the model's constructor
    (contextcloud/model_builds.py), at `certain` where proved, and the send of a signal the workspace defines runs the
    signal's receivers (contextcloud/runtimeentries.py), at `likely`. `flow.path` walks the same graph. Under a held
    test_roots statement (`held`, contextcloud/contracts.py) no test file's symbol, call or store is in it (`_use`)."""
    from contextcloud import implicit
    _use(db, held)
    flow, base = _graph(db)
    graph: Dict[str, List[tuple]] = defaultdict(list)
    for caller, edges in base.items():
        graph[caller] = list(edges)
    sources = implicit.Sources(_meta(db, "cli:repo") or _meta(db, "root"))
    for scope, runs, at, by in implicit.import_runs(db, sources):
        rank = UNKNOWN if by == "module import" else CERTAIN
        graph[scope].append((runs, rank, {"at": at, "by": by, "certainty": NAMES[rank]}))
    from contextcloud import model_builds
    for caller, built, at in model_builds.edges(db, _meta(db, "cli:repo") or _meta(db, "root")):
        for callee in built:
            graph[caller].append((callee, CERTAIN, {"at": at, "by": "model build", "certainty": "certain"}))
    from contextcloud import runtimeentries
    for sender, receiver, at in runtimeentries.send_edges(db):
        graph[sender].append((receiver, LIKELY, {"at": at, "by": "signal send", "certainty": "likely"}))
    _lookup_edges(db, graph)
    flow._graph = graph
    return flow, graph


def _lookup_edges(db, graph) -> None:
    """Add to `graph`, at `unknown`, every function a call that looks its function up by name may run. A call of an
    attribute (`q.run(t)`, `shapes.run(t)`, `self.run()`) looks the name up on an object, and a bare name another
    module binds (`from shapes import run`) was looked up on that module when it was imported. What is found there is
    whatever the object's class, or the module object, holds under the name when the code runs. The index resolves
    the call by the class the text names, but the object may be of another class: `__new__` or a metaclass's
    `__call__` may return one, a store into `__class__` or `__bases__` may change it, an annotation or `cast` may name
    a class it is not, and `sys.modules` may hold another object for a module. So the call may run any function the
    index holds under that last name: every function, method and class of it, and each target of an `import ... as`
    of that name. Any other value bound under the name was read as a value somewhere, which makes it implicitly run,
    or bound by reflection or code from a string, which reads `unknown` (`dynamic_code`), so both walks hold it
    already. A bare name defined in the caller's own module is looked up in that module's own globals, which only a
    binding the same two rules hold can change, and a special method or protocol name is implicitly run, so neither
    adds an edge."""
    from contextcloud.implicit import PROTOCOL_NAMES
    meaning = _call_names(db)
    file_of = {sym: f for sym, f in db.execute("SELECT symbol, file FROM symbols WHERE tier = 'saved'")}
    file_of.update({m: f for f, m in db.execute("SELECT file, module FROM files WHERE tier = 'saved'")})
    added: Dict[str, set] = defaultdict(set)
    for s in _sites(db):
        caller, text = s["caller"], s["name"] or ""
        last = text.rsplit(".", 1)[-1]
        if not caller or not _IDENT.fullmatch(last) or _DUNDER.fullmatch(last) or last in PROTOCOL_NAMES:
            continue
        if "." not in text and (not s["target"] or file_of.get(s["target"]) == file_of.get(caller)):
            continue
        if caller not in added:           # an edge the graph already has keeps its own evidence
            added[caller] = {callee for callee, _, _ in graph.get(caller, ())}
        evidence = {"at": f"{s['file']}:{s['line']}:{s['col']}", "by": "name lookup", "certainty": "unknown"}
        for target in sorted(set(meaning["by_last"].get(last, ())) | meaning["aliases"].get(last, set())):
            for callee in [target] + ([f"{target}.__init__"] if meaning["kinds"].get(target) == "class" else []):
                if callee not in added[caller]:
                    added[caller].add(callee)
                    graph[caller].append((callee, UNKNOWN, evidence))


def _reason_at(db, at: str) -> Optional[str]:
    """Why the call at `file:line:col` is not certain, as a reason word (None when it is certain or unknown to the index)."""
    file, line, col = _parse_at(at)
    rows = _sites(db, " AND e.file = ? AND (e.line = ? AND e.col IS ?)", (file, line, col))
    if rows:
        return rows[0]["reason"]
    row = db.execute("SELECT reason FROM value_calls WHERE tier = 'saved' AND file = ? AND line = ? AND col IS ?",
                     (file, line, col)).fetchone()
    return row[0] if row and row[0] != "none" else None


def _note_at(db, at: str) -> Optional[str]:
    """The call graph's note on the call at `file:line:col`."""
    file, line, col = _parse_at(at)
    row = db.execute("SELECT note FROM edges WHERE kind = 'calls' AND tier = 'saved' AND file = ? AND line = ? AND col IS ?",
                     (file, line, col)).fetchone()
    return row[0] if row else None


def _call_text_at(db, at: str) -> Optional[str]:
    """The text of the call at `file:line:col` (what the code calls, e.g. `alg_obj.verify`)."""
    file, line, col = _parse_at(at)
    rows = _sites(db, " AND e.file = ? AND e.line = ? AND e.col IS ?", (file, line, col))
    return rows[0]["name"] if rows else None


def _places(v: View, ats: List[str]):
    shown, last = [], None
    for at in ats[:3]:
        file, line, col = _parse_at(at)
        shown.append(v.place(file, line, col, bare=file == last))
        last = file
    return shown, (f" and {len(ats) - 3} more" if len(ats) > 3 else "")


def cmd_calls(args) -> int:
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    db = store.db
    function = _resolve(db, args.function)
    if function is None:
        return 2
    v.bind(db)
    _, graph = _graph(db)
    known = _functions(db)
    classes = {s for (s,) in db.execute("SELECT symbol FROM symbols WHERE tier = 'saved' AND symbol_kind = 'class'")}
    drop = lambda c: c.endswith(".__init__") and c not in known and c[:-9] in classes    # the implied constructor
    callees = _grouped((c, NAMES[r], ev["at"]) for c, r, ev in graph.get(function, ()) if not drop(c))
    callers = _grouped((caller, NAMES[r], ev["at"]) for caller, edges in graph.items() for c, r, ev in edges
                       if c == function)
    seen = {at for _, _, ats in callees for at in ats}
    own = _sites(db, " AND e.subject = ?", (function,))
    unnamed = [s for s in own if s["certainty"] != "certain" and not s["has_candidates"]
               and f"{s['file']}:{s['line']}:{s['col']}" not in seen and s["value_place"] not in seen]
    out_callees = []
    for target, certainty, ats in callees:
        reason = _reason_at(db, ats[0]) if certainty != "certain" else None
        out_callees.append({"name": target, "certainty": certainty, "reason": reason, "outside_project": target not in known,
                            "resolved": True, "places": ats, "note": _note_at(db, ats[0]) if reason else None})
    for s in unnamed:
        out_callees.append({"name": s["name"], "certainty": "unknown", "reason": s["reason"], "outside_project": False,
                            "resolved": False, "places": [f"{s['file']}:{s['line']}:{s['col']}"], "note": None,
                            "origin": _receiver_origin(v, s)})
    out_callers = [{"name": c, "certainty": cert, "reason": None, "outside_project": c not in known, "resolved": True,
                    "places": ats} for c, cert, ats in callers]
    from contextcloud import djangoregistered, runtimeentries, urlconf
    routes = urlconf.routes_to(db, function)
    entries = runtimeentries.entries_to(db, function)
    signal_receivers = runtimeentries.signal_callees(db, function)
    unread_lists = runtimeentries.unread_lists(db, function)
    registrations = djangoregistered.registered_to(db, function)
    if v.json:
        def full(items):
            return [{"name": i["name"], "certainty": i["certainty"], "reason": i["reason"],
                     "outside_project": i["outside_project"], "resolved": i["resolved"],
                     "places": [_split_at(a) for a in i["places"]],
                     **receiver_origin.fields(i.get("origin"))} for i in items]
        _emit({"command": "calls", "function": function, "callees": full(out_callees), "callers": full(out_callers),
               "routes": routes, "entries": entries, "signal_receivers": signal_receivers,
               "registrations": registrations, "unread_admin_lists": unread_lists})
        store.close()
        return 0

    def rows(items, why: bool):
        made = []
        for i in items:
            name = i["name"]
            module, rest = v.split(name) if i["resolved"] and not i["outside_project"] and not v.long else ("", v.short(name))
            if not i["resolved"]:
                rest = name
            places, more = _places(v, i["places"])
            row = {"lead": module, "name": rest, "cert": i["certainty"], "kind": i["certainty"], "places": places,
                   "more": more, "tail": "  [outside]" if i["outside_project"] else
                   ("  (no known target)" if not i["resolved"] else "")}
            if why and i["reason"]:
                origin = i.get("origin")
                text = f"why  {i['reason']}" + (f" (parameter {origin['parameter']} has no annotation)" if origin else "")
                sentence = receiver_origin.sentence(origin) if origin else REASON_TEXT.get(i["reason"])
                if v.long and sentence:
                    text += f": {sentence}"
                row["after"] = [text]
            made.append(row)
        return made

    module, rest = v.split(function)
    v.say(f"calls  {module + '  ' if module and not v.long else ''}{v.short(function) if v.long else rest}")
    v.say(f"\ncallees ({len(out_callees) + len(signal_receivers)}):")
    if out_callees:
        v.table(rows(out_callees, True))
    elif not signal_receivers:
        v.say("  none")
    for receiver in signal_receivers:
        _say_signal_receiver(v, receiver)
    v.say(f"\ncallers ({len(out_callers) + len(routes) + len(entries) + len(registrations)}):")
    if out_callers:
        v.table(rows(out_callers, False))
    for route in routes:
        _say_route(v, route)
    for entry in entries:
        _say_entry(v, entry)
    for registration in registrations:
        _say_registration(v, registration)
    if not out_callers and not routes and not entries and not registrations:
        v.say("  none the index knows of")
    for unread in unread_lists:
        v.say()
        v.say(v.wrap(f"admin list not read  {unread['why']}, so the methods it names have no admin row.", 0, 2))
    notes = []
    if routes:
        notes.append("routed  Django calls it on each request to that URL pattern; no call statement in the code does.")
    if entries:
        notes.append("django  Django calls it when the action in brackets happens; no call statement in the code does, and the "
                     "text cannot show the action happens, so it is never certain.")
    if signal_receivers:
        notes.append("signal  the call sends the signal, and Django runs the receiver connected to it; which receivers run "
                     "depends on the sender the call names.")
    if registrations:
        notes.append("registered  Django calls it because a template library or a setting names it; no call statement in the code does.")
    if any(i["outside_project"] for i in [*out_callees, *out_callers]):
        notes.append("[outside]  the target is in an installed package or the standard library, not in this repository.")
    if notes:
        v.say()
        for note in notes:
            v.say(v.wrap(note, 0, 2))
    store.close()
    return 0


def _say_entry(v: View, entry: Dict) -> None:
    """One way Django runs the function with no call statement (contextcloud/runtimeentries.py), a kind of caller of its own."""
    plain, _ = v.place(entry["file"], entry["line"])
    how = _entry_action(entry)
    cert = entry["certainty"]
    text = textwrap.fill(f"django  {cert}  {plain}  {how}", width=v.width, initial_indent="  ", subsequent_indent="          ",
                         break_long_words=False, break_on_hyphens=False)
    if v.color:
        text = text.replace(f"django  {cert}", f"django  {v.paint(cert, cert)}", 1)
    v.say(text)


def _entry_action(entry: Dict) -> str:
    """The bracketed action of a Django entry, in one line."""
    kind, by, about = entry["kind"], entry["declared_by"], entry["about"]
    if kind == "signal_receiver":
        sender = f" from {entry['sender']}" if entry["sender"] else ""
        sent = f", sent in {', '.join(entry['sent_by'][:3])}" if entry["sent_by"] else ""
        return f"[when {about} is sent{sender}, connected by {by}{sent}]"
    if kind == "management_command":
        return f"[when manage.py runs {about}, as {by}]"
    if kind == "app_ready":
        return f"[when Django loads the app {about}]"
    if kind == "admin_hook":
        for_model = f" for {entry['model']}" if entry["model"] else ""
        if by == "super":
            return f"[when the admin uses {about}{for_model}, through super() from {entry['called_from']}{_unserved_text(entry)}]"
        return f"[when the admin uses {about}{for_model}, as {by.replace('_', ' ')}{_unserved_text(entry)}]"
    if kind == "model_hook":
        return f"[when Django saves, validates or shows a {about}, as {by}]"
    return f"[when Django validates or saves the form {about}, as {by}]"


def _unserved_text(entry: Dict) -> str:
    if not entry.get("unserved_site"):
        return ""
    basis = f" ({entry['unserved_basis']}, so any URLconf that binds urlpatterns was counted)" if entry.get("unserved_basis") else ""
    return f", but no URLconf serves the admin site {entry['unserved_site']}{basis}"


def _say_signal_receiver(v: View, receiver: Dict) -> None:
    """One receiver of a signal the function sends: a callee of its own, which no call statement names."""
    plain, _ = v.place(receiver["file"], receiver["line"])
    sender = f" from {receiver['sender']}" if receiver["sender"] else ""
    sent = "sent" if receiver["via"] in ("send", "send_robust") else f"sent by {receiver['via']}"
    text = textwrap.fill(f"signal  {receiver['certainty']}  {v.short(receiver['receiver'])}  [{receiver['signal']}{sender}, "
                         f"{sent} at {plain}, connected at {receiver['registered_at']}]", width=v.width, initial_indent="  ",
                         subsequent_indent="          ", break_long_words=False, break_on_hyphens=False)
    if v.color:
        text = text.replace(f"signal  {receiver['certainty']}", f"signal  {v.paint(receiver['certainty'], receiver['certainty'])}", 1)
    v.say(text)


def _say_route(v: View, route: Dict) -> None:
    """One URLconf route to the function, as a kind of caller of its own: Django runs it, no call statement does."""
    pattern = f'{route["declared_by"]} "{route["pattern"]}"' if route["pattern"] is not None else f'{route["declared_by"]} (pattern not literal)'
    named = f' (name {route["route_name"]})' if route["route_name"] else ""
    if route["via"] == "verb":
        ending = f"  [when the verb matches, through {v.short(route['class'])}.as_view]"
    elif route["via"] == "hook":
        ending = f"  [Django calls it while serving, through {v.short(route['class'])}.as_view]"
    elif route["via"] == "class":
        runs = ", ".join(m.rsplit(".", 1)[1] for m in route["may_run"])
        ending = f"  [may run {runs}]" if runs else ""
    else:
        ending = ""
    plain, _ = v.place(route["file"], route["line"])
    cert = route["certainty"]
    text = textwrap.fill(f"routed  {cert}  {plain}  {pattern}{named}{ending}", width=v.width, initial_indent="  ",
                         subsequent_indent="          ", break_long_words=False, break_on_hyphens=False)
    if v.color:
        text = text.replace(f"routed  {cert}", f"routed  {v.paint(cert, cert)}", 1)
        text = text.replace(plain, v.place(route["file"], route["line"])[1], 1)
    v.say(text)
    if v.long:
        v.say(v.wrap(f"why  {route['why']}", 10))


def _say_registration(v: View, registration: Dict) -> None:
    """One template library or settings registration of the function, a kind of caller of its own beside the routes."""
    via, name = registration["via"], registration["name"]
    if via in ("tag", "filter"):
        what = f'{registration["declared_by"]} "{name}"' if name is not None else f'{registration["declared_by"]} (name not literal)'
    elif via == "middleware_method" and registration["declared_by"] == "returned_function":
        what = f'MIDDLEWARE function returned by {v.short(registration["class"])}'
    elif via == "middleware_method":
        what = f'MIDDLEWARE {registration["declared_by"]} of {v.short(registration["class"])}'
    else:
        what = registration["declared_by"]
    what += f'  [{registration["when"]}]'
    plain, _ = v.place(registration["file"], registration["line"])
    cert = registration["certainty"]
    text = textwrap.fill(f"registered  {cert}  {plain}  {what}", width=v.width, initial_indent="  ",
                         subsequent_indent="              ", break_long_words=False, break_on_hyphens=False)
    if v.color:
        text = text.replace(f"registered  {cert}", f"registered  {v.paint(cert, cert)}", 1)
        text = text.replace(plain, v.place(registration["file"], registration["line"])[1], 1)
    v.say(text)
    if v.long:
        v.say(v.wrap(f"why  {registration['why']}", 14))
        if registration["used_in"]:
            places = ", ".join(f"{use['file']}:{use['line']}" for use in registration["used_in"])
            v.say(v.wrap(f"used in  {places}", 14))


def _grouped(items) -> List[Tuple[str, str, List[str]]]:
    """(name, certainty, the places) one row per name and certainty, the strongest first."""
    places: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for name, certainty, at in items:
        if at not in places[(name, certainty)]:
            places[(name, certainty)].append(at)
    return [(n, c, sorted(a)) for (n, c), a in sorted(places.items(), key=lambda kv: (RANKS[kv[0][1]], kv[0][0]))]


RANKS = {"certain": 0, "likely": 1, "unknown": 2}


# -- between and outline ---------------------------------------------------------------------------------------------------------

def _repo_of(db) -> Optional[str]:
    return _meta(db, "cli:repo")


def _cap(args) -> Optional[int]:
    from contextcloud.modulequery import CAP
    return None if args.all else CAP


def _more(v: View, answer: Dict, what: str) -> None:
    left = answer["counts"]["total"] - answer["shown"]
    if left > 0:
        v.say(f"  ... and {left:,} more {what} (--all lists every one)")


def cmd_between(args) -> int:
    from contextcloud.modulequery import between
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    db = store.db
    _, graph = _graph(db)
    answer = between(db, graph, args.a, args.b, _repo_of(db), _cap(args))
    v.bind(db)
    if "error" in answer:
        print(answer["error"], file=sys.stderr)
        store.close()
        return 2
    store.close()
    if v.json:
        _emit(answer)
        return 0
    a, b = answer["a"], answer["b"]
    v.say(f"between  {a}  and  {b}")
    for key, src, dst in (("a_to_b", a, b), ("b_to_a", b, a)):
        part = answer[key]
        counts = {k: part["counts"][k] for k in ("certain", "likely", "unknown")}
        v.say(f"\n{src} calls {dst}  ({_calls_line(v, counts)})" if part["edges"] else f"\n{src} calls {dst}  none")
        rows = [{"lead": "", "name": f"{v.short(e['caller'])} → {v.short(e['callee'])}", "cert": e["certainty"],
                 "kind": e["certainty"], "places": [v.place(e["file"], e["line"], e["col"])]} for e in part["edges"]]
        if rows:
            v.table(rows)
        _more(v, part, "calls")
    for key, src, dst in (("a_to_b", a, b), ("b_to_a", b, a)):
        part = answer["imports"][key]
        v.say(f"\n{src} imports {dst}  " + (f"{part['counts']['total']:,}" if part["edges"] else "none"))
        rows = [{"lead": "", "name": f"{v.short(e['importer'])} imports {v.short(e['imports'] or '')}", "cert": e["certainty"],
                 "kind": e["certainty"], "places": [v.place(e["file"], e["line"])]} for e in part["edges"]]
        if rows:
            v.table(rows)
        _more(v, part, "imports")
    named = answer["django_strings"]
    if named["a_to_b"]["edges"] or named["b_to_a"]["edges"]:
        for key, src, dst in (("a_to_b", a, b), ("b_to_a", b, a)):
            part = named[key]
            if not part["edges"]:
                continue
            shown = ", ".join(f"{v.place(e['file'], e['line'])[0]} {e['kind']}" for e in part["edges"])
            v.say("\n" + v.wrap(f"{src} names {dst} in Django settings or URLconf text: {shown}", 0, 4))
            _more(v, part, "strings")
    v.say("\nCalls with no known target cannot be placed in either module, so they are not counted here.")
    return 0


def _clip(text: str, width: int, keep_end: bool) -> str:
    """The text cut to `width` with an ellipsis. A dotted name keeps its end (the part that tells names apart), a type or
    a place keeps its start."""
    if len(text) <= width:
        return text
    if width <= 1:
        return "…"[:width]
    return "…" + text[-(width - 1):] if keep_end else text[:width - 1] + "…"


# How narrow each outline column may get, in the order they give up width: the name first, then the kind, then the place,
# and once each is at its first floor a second round of smaller floors for very narrow terminals.
_OUTLINE_FLOORS = (("name", 20), ("kind", 10), ("place", 10), ("name", 12), ("kind", 8), ("place", 6))


def _outline_columns(rows: List[Tuple[str, str, str]], width: int, indent: int, clip: bool) -> List[str]:
    """Lines of name | kind | place, each column as wide as its widest cell. When the lines would pass `width` the name
    columns shrink, the name first, then the kind and place columns (see _OUTLINE_FLOORS); a cell that no longer fits is
    cut with an ellipsis, so a line never wraps inside a column. `clip` False keeps every cell whole (--long)."""
    name_w = max((len(r[0]) for r in rows), default=0)
    kind_w = max((len(r[1]) for r in rows), default=0)
    place_w = max((len(r[2]) for r in rows), default=0)
    if clip:
        widths = {"name": name_w, "kind": kind_w, "place": place_w}
        over = name_w + kind_w + place_w - (width - indent - 4)
        for column, floor in _OUTLINE_FLOORS:
            cut = min(max(over, 0), max(widths[column] - floor, 0))
            widths[column] -= cut
            over -= cut
        name_w, kind_w, place_w = widths["name"], widths["kind"], widths["place"]
    lines = []
    for name, kind, place in rows:
        if clip:
            name, kind, place = _clip(name, name_w, True), _clip(kind, kind_w, False), _clip(place, place_w, True)
        lines.append((" " * indent + f"{name.ljust(name_w)}  {kind.ljust(kind_w)}  {place}").rstrip())
    return lines


def _outline_kind(symbol: Dict) -> str:
    if symbol.get("field"):
        field = symbol["field"]
        return field["type"] + (f" to {field['to']}" if field.get("to") else "")
    return "model" if symbol.get("model") else symbol["kind"]


def cmd_outline(args) -> int:
    from contextcloud.modulequery import outline
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    db = store.db
    answer = outline(db, args.x, _repo_of(db), _cap(args), fold_migrations=not v.json and not args.migrations)
    v.bind(db)
    if "error" in answer:
        print(answer["error"], file=sys.stderr)
        store.close()
        return 2
    store.close()
    if v.json:
        _emit(answer)
        return 0
    v.say(f"outline  {answer['name']}  ({answer['kind']}, {_plural(answer['count'], 'symbol')})")
    if answer.get("submodules"):
        v.say("\nsubmodules:")
        width = max(len(v.short(m["module"])) for m in answer["submodules"])
        for m in answer["submodules"]:
            v.say(f"  {v.short(m['module']).ljust(width)}  {m['symbols']:,}")
    v.say("")
    rows = [(v.short(s["name"]), _outline_kind(s), v.place(s["file"], s["line"])[0]) for s in answer["symbols"]]
    for line in _outline_columns(rows, v.width, 2, clip=not v.long):
        v.say(line)
    left = answer["count"] - answer["shown"]
    if left > 0:
        v.say(f"  ... and {left:,} more symbols (--all lists every one)")
    if answer["migrations_folded"]:
        v.say("")
        for m in answer["migrations"]:
            v.say(v.wrap(f"{v.short(m['package'])} folded: {_plural(m['modules'], 'migration')}, newest {m['newest']}, "
                         f"{_plural(m['symbols'], 'symbol')} (--migrations lists them)"))
    return 0


# -- reaches ------------------------------------------------------------------------------------------------------------------

def _strip_locals(name: str) -> str:
    """Map Python's qualified name spelling (`f.<locals>.g`) to the index's spelling (`f.g`)."""
    return re.sub(r"(?:\.<locals>)+(?=\.)", "", name)


def _protected(db, given: List[str]) -> Optional[List[str]]:
    """The protected names: each argument is a file of names (one per line, # comments) when a file of that name exists,
    else a name. Every name must be a function, method or class of the index, or a module or class prefix of some.
    Nested names spelled with `.<locals>.` are mapped to the index's spelling."""
    names: List[str] = []
    for item in given:
        if os.path.isfile(item):
            names += [ln.split("#")[0].strip() for ln in Path(item).read_text().splitlines() if ln.split("#")[0].strip()]
        else:
            names += [part for part in item.split(",") if part.strip()]
    known = _functions(db)
    resolved: List[str] = []
    missing: List[str] = []
    for raw in names:
        mapped = _strip_locals(raw)
        if raw in known or any(k.startswith(raw + ".") for k in known):
            resolved.append(raw)
        elif mapped != raw and (mapped in known or any(k.startswith(mapped + ".") for k in known)):
            resolved.append(mapped)
        else:
            missing.append(raw)
    if missing:
        print("the protected set names nothing in the index for: " + ", ".join(missing) +
              "\n(give dotted names as the index spells them; `contextcloud calls <name>` finds one)", file=sys.stderr)
        return None
    return resolved


def _reach_site(db, site: Dict, closure: set) -> Dict:
    if site["by"] == "value flow":
        row = db.execute(
            "SELECT targets FROM value_calls WHERE tier = 'saved' AND file = ? AND name_line = ? AND name_col = ?"
            " AND (cc_resolution IS NULL OR cc_resolution <> 'semantic') LIMIT 1",
            (site["file"], site["line"], site["col"]),
        ).fetchone()
        raw = json.loads(row[0] or "[]") if row else []
        targets = [t["target"] for t in raw if isinstance(t, dict) and t.get("target")]
    elif site["target"]:
        targets = [site["target"]]
        if f"{site['target']}.__init__" in closure:
            targets.append(f"{site['target']}.__init__")
    else:
        targets = [c for c in json.loads(site["candidates"] or "[]") if isinstance(c, str)]
    call = targets[0] if len(targets) == 1 else (site["target"] or site["name"])
    if site["by"] == "value flow" and site["value_place"]:
        return {"caller": site["caller"], "call": call, "targets": targets, "at": site["value_place"], "by": "value flow"}
    return {"caller": site["caller"], "call": call, "targets": targets, "file": site["file"], "line": site["line"],
            "col": site["col"], "by": "call graph"}


_IDENT = re.compile(r"[A-Za-z_]\w*")
_LOOKUP_HOOKS = ("__getattr__", "__getattribute__")


def _call_names(db) -> Dict:
    """What the name at a call site can mean in the index. The functions, methods and classes by last name, the names an
    attribute can hold a value under (an attribute stored anywhere, a variable of a module or class), the
    `__getattr__` and `__getattribute__` methods, which answer for any attribute, and each name a module binds by
    `import ... as` with the functions it may stand for (its target, and every function of the target's last name)."""
    kinds = {s: k for s, k in db.execute("SELECT symbol, symbol_kind FROM symbols WHERE tier = 'saved'")}
    from contextcloud.implicit import last_names
    by_last: Dict[str, List[str]] = defaultdict(list)
    for name, kind in kinds.items():
        if kind in ("function", "method", "class"):
            for last in last_names(name):           # a private method also by its mangled name
                by_last[last].append(name)
    holders = {n.rsplit(".", 1)[-1] for (n,) in db.execute(
        "SELECT name FROM edges WHERE tier = 'saved' AND kind = 'writes_attribute' AND name IS NOT NULL")}
    for name, kind in kinds.items():
        if kind == "variable" and "." in name and kinds.get(name.rsplit(".", 1)[0]) not in ("function", "method"):
            holders.add(name.rsplit(".", 1)[-1])
    hooks = sorted(n for last in _LOOKUP_HOOKS for n in by_last.get(last, ()))
    aliases: Dict[str, set] = defaultdict(set)      # a name a module binds by `import ... as` -> what it may mean
    for name, target in db.execute("SELECT name, target FROM edges WHERE tier = 'saved' AND kind = 'imports'"
                                   " AND name IS NOT NULL AND target IS NOT NULL"):
        last = target.rsplit(".", 1)[-1]
        if name != last:
            if kinds.get(target) in ("function", "method", "class"):
                aliases[name].add(target)
            aliases[name].update(by_last.get(last, ()))
    return {"by_last": by_last, "holders": holders, "kinds": kinds, "hooks": hooks, "aliases": aliases}


def _outside_sites(db) -> set:
    """(file, line, col) of every call the index ties to code outside the project (a package or the standard library)."""
    return {(f, l, c) for f, l, c in db.execute(
        "SELECT file, line, col FROM edges WHERE tier = 'saved' AND kind = 'calls' AND outside IS NOT NULL")}


def _unknown_kind(site: Dict, names: Dict, outside: set) -> Tuple[str, List[str]]:
    """What an unknown call can run, by its name. (`named`, the index functions of its last name and of the targets
    of an import alias of that name, with the lookup hooks for an attribute), (`unnamed`, []) for a call with no
    usable name or a name a value is held under, (`outside`, []) for such a call the index ties to outside code, or
    (`nothing`, []) for a name nothing in the index has. An attribute of a name nothing in the index has is `unnamed`
    unless the name is a method of a builtin type, since a value may hold a function under it."""
    text = site["name"] or ""
    last = text.rsplit(".", 1)[-1]
    attribute = "." in text
    resolved_outside = (site["file"], site["line"], site["col"]) in outside or site.get("reason") == "outside_code"
    if not _IDENT.fullmatch(last):
        return ("outside" if resolved_outside else "unnamed"), []
    caller = site["caller"] or ""
    if attribute:
        held = last in names["holders"]
    else:      # a bare name: a parameter or local of the caller or of a function around it, or a module variable
        module = caller.rsplit(".", 1)[0] if "." in caller else caller
        held = names["kinds"].get(f"{caller}.{last}") in ("parameter", "variable") or \
            any(names["kinds"].get(f"{m}.{last}") in ("parameter", "variable") for m in _prefixes(module))
    if held:
        return ("outside" if resolved_outside else "unnamed"), []
    found = list(names["by_last"].get(last, ())) + sorted(names["aliases"].get(last, ()))
    if attribute:
        found += names["hooks"]
    if found:
        return "named", sorted(set(found))
    if attribute and last not in _builtin_methods():
        # a value may hold a function under a name no store shows (a named tuple or data class field, a keyword)
        return ("outside" if resolved_outside else "unnamed"), []
    return "nothing", []


def _builtin_methods() -> frozenset:
    from contextcloud.implicit import BUILTIN_METHODS
    return BUILTIN_METHODS


_NOT_RUN = ("isinstance", "issubclass")


def _function_values(db, functions: set, names: Dict) -> Tuple[Dict[str, List[tuple]], List[str]]:
    """Functions a function in `functions` hands on as a value without calling it there (`sorted(key=self.rank)`,
    `register(handler)`, `return helper`): every Name or attribute it reads, not as the thing called, whose last name is a
    function or method of the index (a class: its constructor), as caller -> [(callee, UNKNOWN, evidence)]. Outside
    code, or a call the index cannot follow, may run such a value, so a walk that would answer `no` takes them as calls.
    Read from each file's text on disk (the files an answer rests on are checked against the index by whoever asks).
    Also returns the functions whose file could not be read, which the caller treats as unknown."""
    import ast
    repo = _meta(db, "cli:repo") or _meta(db, "root")
    by_file: Dict[str, List[str]] = defaultdict(list)
    for sym, file in db.execute("SELECT symbol, file FROM symbols WHERE tier = 'saved' AND symbol_kind IN"
                                " ('function', 'method')"):
        if sym in functions:
            by_file[file].append(sym)
    modules = dict(db.execute("SELECT file, module FROM files WHERE tier = 'saved'"))
    out: Dict[str, List[tuple]] = defaultdict(list)
    unread: List[str] = []
    for file, wanted in sorted(by_file.items()):
        try:
            tree = ast.parse(sourcetext.text(Path(repo, file))) if repo else None
        except (OSError, SyntaxError, ValueError, RecursionError):
            tree = None
        if tree is None:
            unread += wanted
            continue
        want = set(wanted)

        def walk(node, dotted: List[str]) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inner = dotted + [child.name]
                    name = ".".join(inner)
                    if not isinstance(child, ast.ClassDef) and name in want:
                        _values_in(child, name)
                    walk(child, inner)
                else:
                    walk(child, dotted)

        def _values_in(fn, name: str) -> None:
            called, skipped = set(), set()
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    called.add(id(node.func))
                    if isinstance(node.func, ast.Name) and node.func.id in _NOT_RUN and len(node.args) == 2:
                        skipped.update(id(n) for n in ast.walk(node.args[1]))
                elif isinstance(node, ast.ExceptHandler) and node.type is not None:
                    skipped.update(id(n) for n in ast.walk(node.type))
            for deco in fn.decorator_list:
                skipped.update(id(n) for n in ast.walk(deco))
            for node in ast.walk(fn):
                if id(node) in called or id(node) in skipped or node is fn:
                    continue
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    lasts = [node.id]
                elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                    lasts = [node.attr]
                elif isinstance(node, ast.MatchClass):
                    lasts = list(node.kwd_attrs)    # `case object(loud=fn)` reads the attribute `loud` as a value
                else:
                    continue
                for last in lasts:
                    for target in names["by_last"].get(last, ()):
                        callee = f"{target}.__init__" if names["kinds"].get(target) == "class" else target
                        out[name].append((callee, UNKNOWN, {"certainty": "unknown", "by": "function value",
                                                            "value": last,
                                                            "at": f"{file}:{node.lineno}:{node.col_offset}"}))

        walk(tree, [modules.get(file, "")] if modules.get(file) else [])
    return out, unread


def _prefixes(name: str) -> List[str]:
    parts = name.split(".")
    return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]


def _rests_on(db) -> List[Dict]:
    """The indexed files a `no` rests on, with the sha256 each had when indexed: every indexed file. A `no` rests on
    facts of the whole project (no other function has a name a call looks up, no file reads a function as a value or
    holds reflection, no file has a node kind the walk has no rule for), so a change to any file may change it."""
    # main.files: under a held test_roots the walk does not see the test files, and the `no` still rests on them
    return [{"file": f, "sha256": s}
            for f, s in sorted(db.execute("SELECT file, sha256 FROM main.files WHERE tier = 'saved'"))]


def _index_digest(files: List[Dict]) -> str:
    """One digest over the indexed paths and their sha256: one `path<TAB>sha256` line per file, in path order (the
    digest the contract and certificate designs bind to)."""
    import hashlib
    return hashlib.sha256("".join(f"{f['file']}\t{f['sha256']}\n" for f in files).encode("utf-8")).hexdigest()


_DUNDER = re.compile(r"__\w+__")
_PLAIN_DECORATORS = ("builtins.staticmethod", "builtins.classmethod")


def _implicitly_run(db, sources=None) -> Dict[str, str]:
    """The functions code may run without a call that names them, each with the place it is defined: every special
    method, every method of a protocol name, every generator and coroutine, every function a class binds under a
    special name, every decorated function and its decorator, and every method of a class with a base outside the
    index that is not a builtin type (contextcloud/implicit.py says why each is there). A function Django runs on its own
    (a signal receiver, a management command, an admin hook, a model or form method, `ready`: contextcloud/runtimeentries.py)
    is one too, where the rows record it."""
    from contextcloud import implicit, runtimeentries
    found = implicit.implicitly_run(db, sources or implicit.Sources(_meta(db, "cli:repo") or _meta(db, "root")))
    for function, at in runtimeentries.targets(db).items():
        found.setdefault(function, at)
    return found


def _reversed_reach(db, graph, function: str, names: List[str], added: bool = False,
                    held: Optional[Dict] = None) -> Dict:
    """`reaches --reverse` asks whether the protected set reaches `function`, so that a protected function calls it
    directly or through other calls. The walk starts at the protected set and follows every call edge. It also starts
    at every special method and every decorated function of the index and its decorator, since protected code may run
    them without naming them, and goes on from them at `unknown`. It is widened at each unknown call. One whose name the
    index has (`named`, a function, method or class of that last name or a name a module imports under another name)
    adds those functions, and the lookup hooks for an attribute, and the walk goes on from them at `unknown`. Every
    unknown call the index does not tie to outside code (`unnamed`, `named` or `nothing`) may run any function,
    since Python can bind a name to a function in ways the index cannot see, so every reverse answer is then
    `unknown`. The kinds are still counted. A path is never more certain than its weakest edge. With `added`,
    `function` is one an edit adds and the index does not hold. The answer is then `unknown` when it is a special
    method, or a call in the reach that is not certain, or that is resolved to a method (which an override below its
    class may replace), has its last name. `held` are the contract statements that hold and the walk may use
    (contextcloud/contracts.py): under test_roots no test symbol is a start, an implicitly run function, a candidate of
    an unknown call, a function value, a holder, a reflection or a node of the closure (`_use`), since protected
    behaviour is then what protected code does when no test runs. Returns the answer with the closure, its call sites
    and the counts of each kind of unknown call."""
    _use(db, held)
    covered = lambda node: any(node == p or node.startswith(p + ".") for p in names)
    reached = lambda node: node == function or node.startswith(function + ".")
    nodes = set(graph) | {callee for edges in graph.values() for callee, _, _ in edges} | _functions(db)
    starts = sorted(n for n in nodes if covered(n))
    sites = _sites(db)
    by_caller: Dict[str, List[Dict]] = defaultdict(list)
    for s in sites:
        by_caller[s["caller"]].append(s)
    meaning, outside = _call_names(db), _outside_sites(db)
    from contextcloud import implicit
    sources = implicit.Sources(_meta(db, "cli:repo") or _meta(db, "root"))
    widened: Dict[str, List[tuple]] = defaultdict(list)     # caller -> [(callee, UNKNOWN, evidence)] from named unknowns
    kinds: Dict[str, List[Dict]] = defaultdict(list)
    closure = set(starts)
    queue = list(starts)
    if starts:      # the protected code may run any of these without naming them, so the walk goes on from them
        for callee, at in sorted(_implicitly_run(db, sources).items()):
            widened[starts[0]].append((callee, UNKNOWN, {"certainty": "unknown", "by": "special method", "at": at}))
            if callee not in closure:
                closure.add(callee)
                queue.append(callee)
    valued: set = set()
    unread: List[str] = []
    while True:
        while queue:
            node = queue.pop()
            for s in by_caller.get(node, ()):
                if s["certainty"] != "unknown":
                    continue
                kind, found = _unknown_kind(s, meaning, outside)
                kinds[kind].append(s)
                for callee in found:
                    widened[node].append((callee, UNKNOWN, {"certainty": "unknown", "by": "call graph",
                                                            "at": f"{s['file']}:{s['line']}:{s['col']}"}))
            for callee, _, _ in list(graph.get(node, ())) + widened.get(node, []):
                if callee not in closure:
                    closure.add(callee)
                    queue.append(callee)
        fresh = closure - valued
        if not fresh:
            break
        valued |= fresh
        values, missed = _function_values(db, fresh, meaning)
        unread += missed
        for caller, edges in values.items():
            widened[caller] += edges
            for callee, _, _ in edges:
                if callee not in closure:
                    closure.add(callee)
                    queue.append(callee)
    reach_sites = [s for s in sites if s["caller"] in closure]
    unknown_calls = [s for s in reach_sites if s["certainty"] == "unknown"]
    outside_calls = implicit.outside_calls(db, closure, sources) if starts else []
    out = {"closure": closure, "reach_sites": reach_sites, "unknown_calls": unknown_calls,
           "counts": {**{k: len(kinds.get(k, ())) for k in ("named", "unnamed", "outside", "nothing")},
                      "unread": len(unread), "outside_calls": len(outside_calls)},
           "call_names": sorted({(s["name"] or "").rsplit(".", 1)[-1] for s in unknown_calls if s["name"]}),
           "value_calls": sum(1 for s in reach_sites if s["by"] == "value flow")}

    def path_to(node: str, parent: Dict) -> Tuple[str, List[Dict]]:
        edges, cur = [], node
        while parent.get(cur) is not None:
            prev, ev = parent[cur]
            edges.append(dict(ev, call=cur, caller=prev))
            cur = prev
        edges.reverse()
        return cur, edges

    if not added:
        if covered(function) or any(reached(s) for s in starts):
            return dict(out, best={"certainty": "certain", "path": [function], "edges": []}, why=None)
        for level in (CERTAIN, LIKELY, UNKNOWN):
            parent: Dict[str, Optional[tuple]] = {s: None for s in starts}
            queue = list(starts)
            while queue:
                node = queue.pop(0)
                if reached(node):
                    first, edges = path_to(node, parent)
                    return dict(out, best={"certainty": NAMES[level], "path": [first] + [e["call"] for e in edges],
                                           "edges": edges}, why=None)
                extra = widened.get(node, []) if level == UNKNOWN else []
                for callee, rank, evidence in list(graph.get(node, ())) + extra:
                    if rank >= level and callee not in parent:
                        parent[callee] = (node, evidence)
                        queue.append(callee)
        pattern = re.compile(re.escape(function) + r"(?![\w])")
        hits = [s for s in unknown_calls if pattern.search(s["text"])]
    else:
        last = function.rsplit(".", 1)[-1]
        own = {last} | ({function.rsplit(".", 2)[-2]} if last == "__init__" and function.count(".") >= 2 else set())
        # a call resolved for certain to a method may still run an override the edit adds in a class below
        hits = [s for s in reach_sites if (s["certainty"] != "certain" or meaning["kinds"].get(s["target"] or "") ==
                                           "method") and (s["name"] or "").rsplit(".", 1)[-1] in own]
    if added and starts and _DUNDER.fullmatch(function.rsplit(".", 1)[-1]):
        return dict(out, best={"certainty": "unknown", "path": [], "edges": []}, why="special_method", at=None)
    if hits:
        s = min(hits, key=lambda h: (h["file"], h["line"], h["col"] if h["col"] is not None else -1))
        parent = {st: None for st in starts}
        queue = list(starts)
        while queue:
            node = queue.pop(0)
            for callee, _, evidence in list(graph.get(node, ())) + widened.get(node, []):
                if callee not in parent:
                    parent[callee] = (node, evidence)
                    queue.append(callee)
        first, edges = path_to(s["caller"], parent)
        edge = {"caller": s["caller"], "call": function, "certainty": "unknown", "by": "call graph",
                "at": f"{s['file']}:{s['line']}:{s['col']}"}
        return dict(out, best={"certainty": "unknown", "path": [first] + [e["call"] for e in edges] + [function],
                               "edges": edges + [edge]}, why=None)
    if unread:
        return dict(out, best={"certainty": "unknown", "path": [], "edges": []}, why="unread_file", at=None)
    # A `named` or `nothing` call may run a function bound to its name in a way the index cannot see (a computed
    # `setattr`, an import or an assignment expression in a class body, `locals()`, `globals()`, `exec`), so the
    # functions of that name are not all it may run: like an `unnamed` call, it may run any function.
    open_calls = kinds.get("named", []) + kinds.get("nothing", [])
    first = lambda calls: min(calls, key=lambda h: (h["file"], h["line"], h["col"] if h["col"] is not None else -1))
    if kinds.get("unnamed"):
        s = first(kinds["unnamed"])
        return dict(out, best={"certainty": "unknown", "path": [], "edges": []}, why="unnamed_call",
                    at=f"{s['file']}:{s['line']}:{s['col']}")
    if outside_calls:
        s = first(outside_calls)
        return dict(out, best={"certainty": "unknown", "path": [], "edges": []}, why="outside_call",
                    at=f"{s['file']}:{s['line']}:{s['col']}")
    if open_calls:
        s = first(open_calls)
        return dict(out, best={"certainty": "unknown", "path": [], "edges": []}, why="unnamed_call",
                    at=f"{s['file']}:{s['line']}:{s['col']}")
    dynamic = implicit.dynamic_code(db, sources) if starts else None
    if dynamic:
        return dict(out, best={"certainty": "unknown", "path": [], "edges": []}, why=dynamic[0], at=dynamic[1],
                    construct=dynamic[2])
    return dict(out, best={"certainty": "none", "path": [], "edges": []}, why=None)


class _ForwardReach:
    """The forward walk a `no` rests on, run again on a widened graph. From the function asked about it follows every
    call edge and every function a function of the closure hands on as a value (`_function_values`). The closure then
    takes every implicitly run function at `unknown` and walks on from them. `why` is the reason the answer is
    `unknown` (a function handed on that is or reaches protected code, an implicitly run function that reaches it, a
    file that could not be read, or outside code handed a value), else None. What does not depend on the graph is read
    once."""

    def __init__(self, db, function: str, names: List[str], held: Optional[Dict] = None):
        from contextcloud import implicit
        self.db, self.function, self.names = db, function, names
        _use(db, held)
        self.implicit = implicit
        self.sources = implicit.Sources(_meta(db, "cli:repo") or _meta(db, "root"))
        self.sites = _sites(db)
        self.implicitly_run = sorted(_implicitly_run(db, self.sources))
        self.dynamic = implicit.dynamic_code(db, self.sources)
        self.meaning = None

    def covered(self, node: str) -> bool:
        return any(node == p or node.startswith(p + ".") for p in self.names)

    def run(self, graph) -> Dict:
        closure = {self.function}
        valued, unread, handed = set(), [], {}
        parent: Dict[str, Optional[tuple]] = {}       # how the walk first reached each function, for the witness

        def walk(queue: List[str]) -> None:
            while True:
                while queue:
                    node = queue.pop()
                    for callee, _, evidence in list(graph.get(node, ())) + handed.get(node, []):
                        if callee not in closure:
                            closure.add(callee)
                            parent[callee] = (node, evidence)
                            queue.append(callee)
                fresh = closure - valued
                if not fresh:
                    break
                valued.update(fresh)
                self.meaning = self.meaning or _call_names(self.db)
                values, missed = _function_values(self.db, fresh, self.meaning)
                unread.extend(missed)
                for caller, edges in values.items():
                    handed.setdefault(caller, []).extend(edges)
                    for callee, _, evidence in edges:
                        if callee not in closure:
                            closure.add(callee)
                            parent[callee] = (caller, evidence)
                            queue.append(callee)

        walk([self.function])
        own = set(closure)
        handed_to = sorted(n for n in closure if self.covered(n))
        fresh = [n for n in self.implicitly_run if n not in closure]
        closure.update(fresh)
        walk(list(fresh))
        through = [] if handed_to else sorted(n for n in closure if self.covered(n))
        outside_calls = self.implicit.outside_calls(self.db, closure, self.sources)
        why = ("function_value" if handed_to else "special_method" if through else "unread_file" if unread else
               "outside_call" if outside_calls else self.dynamic[0] if self.dynamic else None)
        reach_sites = [s for s in self.sites if s["caller"] in closure]
        unknown_calls = [s for s in reach_sites if s["certainty"] == "unknown"]
        found = None
        if why in (reach_witness.REASON_FUNCTION_VALUE, reach_witness.REASON_SPECIAL_METHOD):
            found = reach_witness.witness(why, parent, handed_to or through, own,
                                          self.implicit.outside_calls(self.db, own, self.sources),
                                          [s for s in unknown_calls if s["name"]])
        pattern = re.compile("|".join(re.escape(n) + r"(?![\w])" for n in self.names))
        direct = reach_witness.direct_uses(self.function, list(graph.get(self.function, ())) +
                                           handed.get(self.function, []), self.covered, unknown_calls, pattern,
                                           _meta(self.db, "cli:repo") or _meta(self.db, "root"))
        return {"closure": closure, "own": own, "why": why, "reach_sites": reach_sites, "witness": found,
                "direct": direct, "construct": self.dynamic[2] if self.dynamic and why == self.dynamic[0] else None,
                "unknown_calls": unknown_calls}


def _disagreement_edges(db, closure: set, reach_sites: List[Dict]) -> Tuple[Dict, List[Tuple[str, str, str, str]]]:
    """Every engine's agreement across the call sites of a reach, and each edge a disagreeing engine names there as
    (engine, caller, target, file:line:col)."""
    from contextcloud.edge_evidence import reach_agreement
    ordered = sorted(reach_sites, key=lambda s: (s["file"], s["line"], s["col"] if s["col"] is not None else -1,
                                                 s["caller"] or ""))
    agreement = reach_agreement(db, [_reach_site(db, s, closure) for s in ordered])
    edges = [(entry["engine"], edge["caller"], edge["target"], f"{edge['file']}:{edge['line']}:{edge['col']}")
             for entry in agreement["engines"] for edge in entry["edges"] if edge.get("caller") and edge.get("target")]
    return agreement, edges


# The version of the rules a `no` was reached by. A reader that keeps answers (PrismPath's cache) takes a `no` as an
# answer only from rules at or above the version it asks for. PrismPath keeps a `no` as evidence and does not allow
# an edit on it. 1 walked an engine's method target alone. 2 walks every
# function of its last name and every target of a `candidates` answer. 3 also reads `unknown` when that last name is
# one a value is held under, since an override bound by assignment runs a function of another name. 4 reads `unknown`
# for every method target, since Python can bind a method name to a function of any name in ways that leave no trace
# the index can see (a computed `setattr`, an import or an assignment expression in a class body, `locals()`), and the
# reverse walk reads every unknown call it cannot tie to outside code as `unknown` for the same reason. 5 holds every
# function read as a value anywhere as implicitly run, and reads reflection or code run from a string as `unknown`,
# since either may bind a special method to a function of another name. 6 walks the top level code an import runs and
# the body a class statement runs, takes every function of its last name for a call that looks its function up by name
# (the object may be of another class, the module replaced), keeps off the pure list the outside code that calls a
# plain method of what it is handed, counts a call of outside code that is not pure whatever it is handed, reads a name
# a text spells as a value, and reads the builtins module, `sys.modules` and a lookup function under any name as
# dynamic code. 7 reads by allowlists what 6 read by lists of words: every node kind has a rule of the walk
# or reads `unknown`, a file is free of reflection only when every name, attribute and text it holds is on a closed
# list and it stores into no outside state, the pure list is held by probes on the running Python, a `match` class
# pattern's keywords and a private method's mangled name are read, an import name may be any module whose name ends in
# it, `json` handed `cls` is not pure, and every `no` rests on every indexed file, with one digest over them.
# 8 reads every name an import spells by the special name list, holds every scope with a lambda or a generator
# expression as implicitly run, allows an outside chain only through names the listed module itself gives and never
# to a mutable value it holds, reads `match` keywords and a computed `__match_args__` by the reflection rule, and reads
# a startup file or a module that shadows the standard library or a listed module as `unsupported_construct`.
WIDENING_RULES = 8


def _widen(db, graph, closure: set, reach_sites: List[Dict], rerun, hit=None) -> Dict:
    """A `no` widened at every engine disagreement in its reach. Each call site of the reach where another engine
    names a definite different target inside the repository, or several targets of which some inside it are not
    Context Cloud's, adds each such target as one more possible edge from the site's caller, at `unknown` (a class
    adds its constructor too). A target that is a method makes the answer `unknown`. An engine names the method of
    the receiver's declared class, and what runs may be an override below it, in a class the index may not hold, or
    a function of any name bound to the method's name in a way that leaves no trace in the index (a computed
    `setattr`, an import or an assignment expression in a class body, a store through `locals()`, a call of `type`
    with a dict). No set of functions the index can name is sure to hold it, so no walk from a method target is sound.
    A function or a class target is walked as Context Cloud walks its own resolved edges to one, and a class's
    construction runs implicitly run functions, which both walks already hold. `hit`, when given, says whether a
    target is a name the site may run that the question is about (`--added`), which makes the answer `unknown`.
    The walk is run again
    on the widened graph by `rerun`, with every rule it has, and the sites of the new reach are cross checked in turn,
    until a round adds no edge. The answer stays `no` only when the final walk still answers `no` on the widened
    graph, so it covers only the union of the targets inside the repository that the engines name at
    Context Cloud's call sites (an engine target outside the repository, or an engine edge at a site Context Cloud
    does not have, is not one). A disagreeing target that is not a function, method or class of the index (a module,
    a variable, a name the index spells otherwise) cannot be walked from, so it makes the answer `unknown`. Returns
    the final closure, its sites and unknown calls, the agreement read on it, whether the answer is still `no`, how
    many edges were added, by engine, and the rounds."""
    known = _functions(db)
    meaning = None
    added: Dict[Tuple[str, str], Dict] = {}
    by_engine: Dict[str, int] = defaultdict(int)
    out = {"none": True, "closure": closure, "reach_sites": reach_sites,
           "unknown_calls": [s for s in reach_sites if s["certainty"] == "unknown"], "walked": None, "rounds": 0}
    while True:
        agreement, edges = _disagreement_edges(db, out["closure"], out["reach_sites"])
        out["agreement"] = agreement
        new = []
        for engine, caller, target, at in edges:
            key = (caller, target)
            if key not in added:
                added[key] = {"engines": {engine}, "at": at}
                new.append(key)
                by_engine[engine] += 1
            elif engine not in added[key]["engines"]:
                added[key]["engines"].add(engine)
                by_engine[engine] += 1
        if not new:
            break
        out["rounds"] += 1
        if any(target not in known for _, target in new):
            out["none"] = False         # a target the walk cannot follow: not a function, method or class of the index
            break
        if hit is not None and any(hit(target) for _, target in added):
            out["none"] = False         # the site may run the function the question is about
            break
        meaning = meaning or _call_names(db)
        if any(meaning["kinds"].get(target) == "method" for _, target in added):
            out["none"] = False         # what a call on the declared receiver runs cannot be bounded from the index
            break
        widened = dict(graph)
        extra: Dict[str, List[tuple]] = defaultdict(list)
        for (caller, target), item in added.items():
            evidence = {"certainty": "unknown", "by": "engine disagreement", "at": item["at"]}
            for callee in [target] + ([f"{target}.__init__"] if f"{target}.__init__" in known else []):
                extra[caller].append((callee, UNKNOWN, evidence))
        for caller, more in extra.items():
            widened[caller] = list(graph.get(caller, ())) + more
        again = rerun(widened)
        out.update(closure=again["closure"], reach_sites=again["reach_sites"], unknown_calls=again["unknown_calls"],
                   walked=again.get("walked"))
        if not again["none"]:
            out["none"] = False
            break
    out["added"] = len(added)
    out["by_engine"] = dict(sorted(by_engine.items()))
    return out


# Why a statement that holds is not used by one answer.
_NOT_USED = {
    "no_rebinding": "the walks of widening rules version 8 have no part this statement makes unnecessary: a call "
                    "through a name may still be a call of outside code or of a lambda a variable holds",
}


def _contract_text(path: str) -> Optional[str]:
    """The text of the contract in the file `path`, or standard input for `-` (None, with a message, when it cannot be
    read)."""
    try:
        return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        print(f"the contract {path} cannot be read", file=sys.stderr)
        return None


def _contracts_for(db, path: str, function: str, names: List[str]) -> Optional[Tuple[Dict, Dict]]:
    """(the `contracts` member of the answer, the statements the walk may use) for the contract in the file `path`,
    checked on this index (contextcloud/contracts.py). Only a statement that holds is used, and test_roots only when
    neither the function asked about nor a protected name is a test symbol or module. None, with a message, when the
    file cannot be read."""
    from contextcloud import contracts as C
    text = _contract_text(path)
    if text is None:
        return None
    checked = C.check(db, text, _meta(db, "cli:repo") or _meta(db, "root"))
    held: Dict = {}
    out = []
    for item in checked["statements"]:
        entry = {"statement": item["statement"], "state": item["state"], "used": False,
                 "witness": item["witness"], "reason": item["reason"]}
        if item["state"] == C.HOLDS and item["statement"] == "test_roots" and "test_roots" not in held:
            files = item["uses"]["test_files"]
            modules = {m for f, m in db.execute("SELECT file, module FROM main.files WHERE tier = 'saved'") if f in
                       set(files) and m}
            symbols = {s for s, f in db.execute("SELECT symbol, file FROM main.symbols WHERE tier = 'saved'")
                       if f in set(files)} | modules
            inside = lambda n: any(n == t or n.startswith(t + ".") for t in modules) or n in symbols
            if inside(function) or any(inside(n) for n in names):
                entry["reason"] = "the function asked about or a protected name is in the test roots"
            else:
                held["test_roots"] = {"test_files": files}
                entry["used"] = True
        elif item["state"] == C.HOLDS:
            entry["reason"] = _NOT_USED.get(item["statement"], "the walk has no use for it")
        out.append(entry)
    return {"format": checked["format"], "binding": checked["binding"], "statements": out,
            **({"problem": checked["problem"]} if checked.get("problem") else {})}, held


def cmd_contracts(args) -> int:
    """`contextcloud contracts`: each statement of the contract checked on the index (contextcloud/contracts.py)."""
    from contextcloud import contracts as C
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    text = _contract_text(args.contract)
    if text is None:
        store.close()
        return 2
    checked = C.check(store.db, text, _meta(store.db, "cli:repo") or _meta(store.db, "root"))
    store.close()
    if v.json:
        _emit({"command": "contracts", **checked})
        return 0
    if checked.get("problem"):
        v.say(checked["problem"])
    for item in checked["statements"]:
        line = f"{item['statement'] or '(unnamed)'}  {item['state']}"
        if item["witness"]:
            w = item["witness"]
            line += f"  {w['file']}:{w['line']}:{w['col']}  {w['what']}"
        if item["reason"]:
            line += f"  ({item['reason']})"
        v.say(v.wrap(line, 0, 4))
    v.say(f"binding  {checked['binding']}")
    return 0


def _overlay_texts(overlays: List[str]) -> Optional[Dict[str, str]]:
    """The proposed text of each `--overlay PATH=FILE`, by PATH. None, with a message on stderr, when one cannot be used, which is
    when it is not PATH=FILE, not a Python file, or a FILE that is not a regular text file within the size the map reads."""
    from contextcloud import workspace
    texts: Dict[str, str] = {}
    for item in overlays:
        rel, equals, holder = item.partition("=")
        if not equals or not rel or not holder:
            print(f"--overlay {item!r}: expected PATH=FILE, the workspace-relative path and the file that holds its text",
                  file=sys.stderr)
            return None
        if not rel.endswith(".py") or "\x00" in rel:
            print(f"--overlay {rel!r}: only a Python file can be overlaid", file=sys.stderr)
            return None
        try:
            info = os.stat(holder)
            if not stat.S_ISREG(info.st_mode) or info.st_size > workspace.MAX_FILE_BYTES:
                raise ValueError("not a regular file, or over the size limit")
            text = Path(holder).read_bytes().decode("utf-8")
            if "\x00" in text:
                raise ValueError("it holds a NUL")
        except (OSError, ValueError) as error:     # UnicodeDecodeError is a ValueError
            print(f"--overlay {item!r}: {holder} cannot be read as text ({type(error).__name__}: {error})", file=sys.stderr)
            return None
        texts[rel] = text
    return texts


def _overlay_store(args, scope: ExitStack):
    """The store `reaches --overlay` asks: an in memory copy of the index, opened read only and never written, in which
    each overlaid file is indexed again as if the repository held the proposed text, and so is every file that depends on
    it. The text is read through `sourcetext`, which `scope` keeps in force until the command ends, so every pass that
    reads source later reads the proposed text too. None, with a message on stderr, when the overlay or the index cannot
    be used."""
    from contextcloud import sourcetext, workspace
    from contextcloud.indexer import Indexer
    from contextcloud.store import Store
    path = _index_path(args)
    if not path.is_file():
        print(f"no index at {path}: run `contextcloud index <repo>` first, or give --index", file=sys.stderr)
        return None
    texts = _overlay_texts(args.overlay)
    if texts is None:
        return None
    try:
        store = Store.overlay_copy(path)
    except Exception as error:     # noqa: BLE001  an index that is not one, or that cannot be read
        print(f"the index at {path} cannot be read ({type(error).__name__}: {error})", file=sys.stderr)
        return None
    scope.callback(store.close)
    repo = _meta(store.db, "cli:repo")
    if not repo or not Path(repo).is_dir():
        print("the repository the index was made from is not recorded or not there (`contextcloud index <repo>`)", file=sys.stderr)
        return None
    for rel in texts:
        try:
            workspace.confined(Path(repo), rel)
        except workspace.Refused as error:
            print(f"--overlay {rel!r}: {error}", file=sys.stderr)
            return None
        if (Path(repo) / rel).exists() and not (Path(repo) / rel).is_file():
            print(f"--overlay {rel!r}: that path is not a file in the repository", file=sys.stderr)
            return None
    python = _meta(store.db, "cli:python")
    scope.enter_context(sourcetext.overlaid(Path(repo), texts))
    # No other engine is asked (they read the disk), and files are resolved here, since a worker process would not
    # see the overlay.
    Indexer(Path(repo), store, environment_path=python if python != sys.executable else None, workers=0,
            evidence=[]).sync_saved(changed=sorted(texts), note="overlay")
    return store


def cmd_reaches(args) -> int:
    """`reaches`, answered from the index, or from an in memory copy of it that reads as the proposed text with `--overlay`."""
    with ExitStack() as scope:
        if args.overlay:
            store = _overlay_store(args, scope)
        else:
            store = _open(args)
        if store is None:
            return 2
        return _answer_reaches(args, store)


def _answer_reaches(args, store) -> int:
    v: View = args.view
    db = store.db
    reverse = bool(getattr(args, "reverse", False))
    added = bool(getattr(args, "added", False))
    if added and not reverse:
        print("--added asks the reverse question only: give --reverse too", file=sys.stderr)
        return 2
    function = args.function if added else _resolve(db, args.function)
    if function is None:
        return 2
    names = _protected(db, args.protected)
    if names is None:
        return 2
    contracts, held = None, {}
    if getattr(args, "contract", None):
        found = _contracts_for(db, args.contract, function, names)
        if found is None:
            store.close()
            return 2
        contracts, held = found
    v.bind(db)
    flow, graph = _reach_graph(db, held)
    order = {"certain": 3, "likely": 2, "unknown": 1, "none": 0}
    best = {"certainty": "none", "path": [], "edges": []}
    walked: Dict = {}
    if reverse:
        walked = _reversed_reach(db, graph, function, names, added, held)
        best, unknown_calls, reach_sites, closure = (walked["best"], walked["unknown_calls"], walked["reach_sites"],
                                                     walked["closure"])
    else:
        for name in names:
            found = flow.path(function, name)
            if order[found["certainty"]] > order[best["certainty"]]:
                best = found
        unknown_calls = []
        reach_sites = []
        closure = {function}
    covered = lambda node: any(node == p or node.startswith(p + ".") for p in names)
    pattern = re.compile("|".join(re.escape(n) + r"(?![\w])" for n in names))
    forward = None
    found_witness, direct = None, []
    if best["certainty"] == "none" and not reverse:
        # No path along calls the index names. A call it left unknown may still run a protected function (an override
        # of a method declared on a base class is the usual one): the nearest such call makes the answer `unknown`.
        # The closure also holds every implicitly run function at `unknown` and goes on from them: almost every
        # function compares, formats, iterates or hands a value to outside code, which may run any of them.
        forward = _ForwardReach(db, function, names, held)
        reached = forward.run(graph)
        closure, reach_sites, unknown_calls = reached["closure"], reached["reach_sites"], reached["unknown_calls"]
        found_witness, direct = reached["witness"], reached["direct"]
        if reached["why"]:
            best = {"certainty": "unknown", "path": [], "edges": []}
            walked = {"why": reached["why"], "construct": reached.get("construct")}
        hits = []
        for s in unknown_calls:
            if s["caller"] not in reached["own"]:
                continue
            found = pattern.search(s["text"])
            reach = flow.path(function, s["caller"]) if s["caller"] != function else {"path": [function], "edges": []}
            if found and (reach["edges"] or s["caller"] == function):
                hits.append((len(reach["edges"]), s, reach, found.group(0)))
        if hits:
            _, s, reach, goal = min(hits, key=lambda h: (h[0], h[1]["file"], h[1]["line"]))
            edge = {"caller": s["caller"], "call": goal, "certainty": "unknown", "by": "call graph",
                    "at": f"{s['file']}:{s['line']}:{s['col']}"}
            best = {"certainty": "unknown", "path": reach["path"] + [goal], "edges": reach["edges"] + [edge]}
    widening = None
    if best["certainty"] == "none":
        # A call site in the reach where another engine names a different target inside the repository is one more
        # possible edge: the walk takes it at `unknown` and goes on, until no site of the reach adds one (`_widen`).

        def rerun(widened_graph) -> Dict:
            if reverse:
                again = _reversed_reach(db, widened_graph, function, names, added, held)
                return {"none": again["best"]["certainty"] == "none", "closure": again["closure"],
                        "reach_sites": again["reach_sites"], "unknown_calls": again["unknown_calls"], "walked": again}
            again = forward.run(widened_graph)
            hit = any(pattern.search(s["text"]) for s in again["unknown_calls"] if s["caller"] in again["own"])
            return {"none": not again["why"] and not hit and not any(covered(n) for n in again["closure"]),
                    "closure": again["closure"], "reach_sites": again["reach_sites"],
                    "unknown_calls": again["unknown_calls"]}

        hit = None
        if reverse and added:       # an engine's target is a name the site may run, as the site's own name is
            last = function.rsplit(".", 1)[-1]
            own = {last} | ({function.rsplit(".", 2)[-2]} if last == "__init__" and function.count(".") >= 2 else set())
            hit = lambda target: target.rsplit(".", 1)[-1] in own
        widening = _widen(db, graph, closure, reach_sites, rerun, hit)
        if widening["rounds"]:
            if widening["none"]:
                closure, reach_sites, unknown_calls = (widening["closure"], widening["reach_sites"],
                                                       widening["unknown_calls"])
                if reverse:
                    walked = widening["walked"]
            else:
                best = {"certainty": "unknown", "path": [], "edges": []}
                walked = {**walked, "why": "engine_disagreement"} if reverse else {"why": "engine_disagreement"}
    certainty = best["certainty"]
    weakest = reason = note = None
    if certainty in ("likely", "unknown") and best["edges"] and \
            not any(e["certainty"] == certainty for e in best["edges"]):
        # no edge of the path says why it is not certain (an edge may carry the resolution's own word, `heuristic`):
        # read it as `unknown`, an uncertified edge, never as a failure
        certainty = "unknown"
        best = {**best, "certainty": "unknown"}
        reason = "uncertified_edge"
        walked = {**walked, "why": "uncertified_edge"}
    elif certainty in ("likely", "unknown") and best["edges"]:
        weakest = next(e for e in best["edges"] if e["certainty"] == certainty)
        reason = _reason_at(db, weakest["at"]) or _EDGE_REASONS.get(weakest.get("by") or "")
        note = _note_at(db, weakest["at"])
        if reason is None and weakest.get("by") == "function value":
            reason = "function_value"
        if reason is None and weakest.get("by") == "special method":
            reason = "special_method"
    elif walked.get("why"):
        reason = walked["why"]
    answer = "no" if certainty == "none" else certainty
    from contextcloud.edge_evidence import label as engine_label, path_agreement, reach_agreement
    if widening is not None:
        # the agreement read on the final closure: an engine agrees only when it answered at every call site of it
        # and named a target Context Cloud names there, so a disagreement the widening absorbed never counts as one
        agreement = widening["agreement"]
    else:
        agreement = path_agreement(db, best["edges"])
    absorbed = answer == "no" and agreement["engines_disagree"] > 0
    if found_witness is not None and (found_witness["reason"] != reason or best["path"]):
        found_witness = None        # the answer was settled another way (a widening, a path): it is not this witness's
    reason_text = REASON_TEXT.get(reason or "") or None
    if reason == "special_method" and not reverse:
        reason_text = reach_witness.FORWARD_SPECIAL_METHOD
    origin = None
    if weakest and reason == "unresolved":
        # the same explanation `unknowns`, `calls` and `why` give, from the one helper
        origin = _origin_at(v, db, *_parse_at(weakest["at"]))
        reason_text = receiver_origin.sentence(origin) if origin else reason_text
    if found_witness is not None and found_witness["via"] and found_witness["via"]["kind"] == "unknown_call":
        via = found_witness["via"]
        via["origin"] = _origin_at(v, db, via["file"], via["line"], via["col"])
    if v.json:
        _emit({"command": "reaches", "from": function, "protected": names, "certainty": answer,
               **({"direction": "reverse"} if reverse else {}),
               "to": best["path"][-1] if best["path"] else None, "path": best["path"], "reason": reason,
               "reason_text": reason_text, **receiver_origin.fields(origin),
               "reason_witness": reach_witness.json_witness(found_witness),
               "direct": direct,
               "weakest": ({"caller": weakest["caller"], "call": weakest["call"], **_split_at(weakest["at"])}
                           if weakest else None),
               "witness": [{"caller": e["caller"], "call": e["call"], "certainty": e["certainty"], "by": e["by"],
                            **_split_at(e["at"])} for e in best["edges"]],
               "engines": agreement["engines"],
               "engines_agree": agreement["engines_agree"],
               "engines_disagree": agreement["engines_disagree"],
               "unknown_calls_in_reach": len(unknown_calls) if answer == "no" else None,
               "functions_in_reach": len(closure) if answer == "no" else None,
               **({"disagreements_absorbed": True} if absorbed else {}),
               **({"widening_rules": WIDENING_RULES} if answer == "no" else {}),
               **({"disagreement_edges": {"added": widening["added"], "by_engine": widening["by_engine"],
                                          "rounds": widening["rounds"]}} if widening and widening["rounds"] else {}),
               **({"construct": walked["construct"]} if walked.get("construct") else {}),
               **({"added": True} if added else {}),
               **({"unknown_named": walked["counts"]["named"], "unknown_unnamed": walked["counts"]["unnamed"],
                   "unknown_outside": walked["counts"]["outside"], "unknown_nothing": walked["counts"]["nothing"],
                   "unknown_call_names": walked["call_names"], "value_calls_in_reach": walked["value_calls"],
                   "outside_calls_in_reach": walked["counts"]["outside_calls"],
                   "unnamed_at": walked.get("at")} if reverse else {}),
               **({"files": _rests_on(db), "index_digest": _index_digest(_rests_on(db))}
                  if answer == "no" else {}),
               **({"contracts": contracts} if contracts is not None else {})})
        store.close()
        return 0
    last = v.short(best["path"][-1]) if best["path"] else None
    if v.long:
        head_from, head_to = v.short(function), last
    else:
        head_from, head_to = v.split(function)[1], (v.split(best["path"][-1])[1] if best["path"] else None)
    if reverse and best["path"]:      # the path runs from a protected function to the one asked about
        first = best["path"][0]
        head_from, head_to = (v.short(first), v.short(function)) if v.long else (v.split(first)[1], v.split(function)[1])
    if certainty == "none" and reverse:
        v.say(v.wrap(f"reached  no   none of the {len(names)} protected names → {head_from}", 0, 4))
        v.say()
        v.say(v.wrap("no call path from the protected set to it, and no call the protected set could not resolve names it."))
        if unknown_calls:
            v.say(v.wrap(f"Caution: {_plural(len(unknown_calls), 'call')} inside the {_plural(len(closure), 'function')} the "
                         f"protected set can reach {'is' if len(unknown_calls) == 1 else 'are'} unknown."))
        if absorbed:
            v.say(v.wrap(f"disagreeing engines: {', '.join(engine_label(e['engine']) for e in agreement['engines'] if e['verdict'] == 'disagree')}"
                         f" (each other target was walked as one more possible edge, {_plural(widening['added'], 'edge')} in all)"))
        store.close()
        return 0
    if certainty == "none":
        v.say(v.wrap(f"reaches  no   {head_from} → none of the {len(names)} protected names", 0, 4))
        v.say()
        v.say(v.wrap("no call path from it to the protected set, and no call it could not resolve names a protected function."))
        if unknown_calls:
            v.say(v.wrap(f"Caution: {_plural(len(unknown_calls), 'call')} inside the {_plural(len(closure), 'function')} it can "
                         f"reach {'is' if len(unknown_calls) == 1 else 'are'} unknown, so this `no` holds only as far as "
                         f"the index can follow calls (see `contextcloud unknowns`)."))
        if absorbed:
            v.say(v.wrap(f"disagreeing engines: {', '.join(engine_label(e['engine']) for e in agreement['engines'] if e['verdict'] == 'disagree')}"
                         f" (each other target was walked as one more possible edge, {_plural(widening['added'], 'edge')} in all)"))
        store.close()
        return 0
    if certainty == "unknown" and not best["path"]:
        head = v.wrap(f"reaches  {certainty:<7}   {head_from} → any of the {len(names)} protected names", 0, 4)
        v.say(head.replace(certainty, v.paint(certainty, certainty), 1) if v.color else head)
        v.say()
        if not reverse:
            _direct_use(v, function, names, direct, found_witness, reason)
        _because(v, certainty, reason, note, None, witness=found_witness,
                 text=reason_text if not reverse else None)
        disagreeing = [engine_label(e["engine"]) for e in agreement["engines"] if e["verdict"] == "disagree"]
        if disagreeing:
            v.say()
            v.say(v.wrap("disagreeing engines: " + ", ".join(disagreeing), 2, 4))
        store.close()
        return 0
    head = v.wrap(f"reaches  {certainty:<7}   {head_from} → {head_to}", 0, 4)
    v.say(head.replace(certainty, v.paint(certainty, certainty), 1) if v.color else head)
    v.say()
    path, edges = best["path"], best["edges"]
    rows = []
    for i, name in enumerate(path):
        module, rest = ("", v.short(name)) if v.long else v.split(name)
        edge = edges[i] if i < len(edges) else None
        lead = (module if i in (0, len(path) - 1) else "↓") if not v.long else ("↓" if i else "")
        row = {"lead": lead, "name": rest}
        if edge is None:
            row.update(cert="protected", kind="protected")
        else:
            row.update(cert=edge["certainty"], kind=edge["certainty"], places=[v.at(edge["at"])],
                       tail=("  " + edge["by"] if v.long else "") + ("  ← weakest" if edge is weakest else ""))
        rows.append(row)
    v.table(rows)
    if weakest:
        v.say()
        _because(v, certainty, reason, note, _call_text_at(db, weakest["at"]) or weakest["call"],
                 "the edge is a candidate the index could not confirm" if certainty == "unknown"
                 else "the weakest call on the path has more than one possible target",
                 text=receiver_origin.sentence(origin) if origin else None)
        if v.long:
            plain, styled = v.at(weakest["at"])
            v.say(v.wrap(f"weakest call: {v.short(weakest['caller'])} -> {v.short(weakest['call'])} at {plain}", 2, 4))
    disagreeing = [engine_label(e["engine"]) for e in agreement["engines"] if e["verdict"] == "disagree"]
    if disagreeing:
        v.say()
        v.say(v.wrap("disagreeing engines: " + ", ".join(disagreeing), 2, 4))
    store.close()
    return 0


# -- why ------------------------------------------------------------------------------------------------------------------

def cmd_why(args) -> int:
    from contextcloud import witness as W
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    if not W.read_stored_certification(store.db):
        # the answers on the edges are not the current certification's (an index made before stamps, or code or files
        # that moved since), so a copy that may be certified answers, and the index stays as it is
        store = _open(args, certifies=True)
        if store is None:
            return 2
    db = store.db
    parts = args.place.rsplit(":", 2)
    numeric = [p for p in parts[1:] if p.isdigit()]
    if len(parts) < 2 or len(numeric) != len(parts) - 1 or (len(parts) == 3 and not parts[1].isdigit()):
        print("give the place as file:line or file:line:col", file=sys.stderr)
        return 2
    file, line, col = _file_name(db, parts[0]), int(parts[1]), int(parts[2]) if len(parts) == 3 else None
    found = W.witness(db, "saved", file, line, col)
    if found is None or not found["certified"]:
        valued = W.value_witness(db, "saved", file, line, col)
        found = valued if valued is not None else found
    db.commit()
    if found is None:
        print(f"no call at {file}:{line} in the index", file=sys.stderr)
        return 1
    v.bind(db)
    certified = bool(found["certified"])
    certainty = "certain" if certified else {"heuristic": "likely"}.get(found["certainty"], found["certainty"])
    if certainty not in ("likely", "unknown"):
        certainty = "unknown" if not certified else certainty
    reason = None
    if not certified:
        reason = found.get("rule") or found.get("reason") or ""
        if reason not in REASON_TEXT:
            named = re.search(r"`(\w+)` rule", found.get("reason") or "")
            reason = named.group(1) if named else (found.get("reason") or "")
    note = found.get("note")
    # `why` words an unresolved call as "not resolved to one definition", so the call graph's own reason is read back.
    origin = None
    if not certified:
        origin = _origin_at(v, db, found["file"], found["line"], found["col"])
    if v.json:
        _emit({"command": "why", "file": found["file"], "line": found["line"], "col": found["col"],
               "caller": found["caller"], "call": found["call"], "certified": certified, "certainty": certainty,
               "target": found.get("target") if certified else None, "reason": reason or None,
               "reason_text": receiver_origin.sentence(origin) if origin else REASON_TEXT.get(reason or "") or None,
               **receiver_origin.fields(origin), "witness": found})
        store.close()
        return 0 if certified else 3
    plain, styled = v.place(found["file"], found["line"], found["col"])
    caller = v.short(found["caller"]) if v.long else v.split(found["caller"])[1]
    if v.long:
        text = W.as_text(found)
        first, _, rest = text.partition("\n")
        head = v.wrap(first, 0, 4)
        if v.color:
            head = head.replace(plain, styled, 1).replace("(certain)", f"({v.paint('certain', 'certain')})")
        v.say(head)
        for ln in rest.splitlines():
            lead = len(ln) - len(ln.lstrip())
            v.say(v.wrap(ln.strip(), lead, lead + 4))
        if not certified:
            if origin:
                v.say(v.wrap(receiver_origin.sentence(origin)))
            elif reason in REASON_TEXT:
                v.say(v.wrap(REASON_TEXT[reason]))
    else:
        target = v.split(found["target"])[1] if certified and found.get("target") else None
        v.say(f"why  {v.paint(f'{certainty:<7}', certainty)}   {styled}")
        v.say(v.wrap(f"{caller} calls {found['call']}" + (f" → {target}" if target else "")))
        if certified:
            rules = list(dict.fromkeys(a["rule"] for a in found["assumptions"]))
            v.say()
            v.say(v.wrap("rests on  " + ", ".join(rules) + "   (--long for each one's evidence and what breaks it)", 2, 12))
        else:
            v.say()
            _because(v, certainty, reason, note, found["call"], "",
                     text=receiver_origin.sentence(origin) if origin else None)
    store.close()
    return 0 if certified else 3


# -- unknowns ------------------------------------------------------------------------------------------------------------------

def cmd_unknowns(args) -> int:
    v: View = args.view
    store = _open(args)
    if store is None:
        return 2
    v.bind(store.db)
    sites = _sites(store.db)
    unknown = [s for s in sites if s["certainty"] == "unknown"]
    # An unresolved call whose receiver is an unannotated parameter is grouped apart from the rest, with the same
    # reason word, so the JSON keeps `unresolved` and adds the sub-note.
    groups: Dict[Tuple[str, Optional[str]], List[Dict]] = defaultdict(list)
    origins: Dict[int, Dict] = {}
    for s in unknown:
        origin = _receiver_origin(v, s)
        if origin is not None:
            origins[id(s)] = origin
        groups[(s["reason"] or "unresolved", receiver_origin.WHY_UNKNOWN if origin else None)].append(s)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0][0], kv[0][1] or ""))
    shown = ordered[:args.top]
    group_text = lambda reason, why: (receiver_origin.GROUP_TEXT if why else
                                      REASON_TEXT.get(reason, "No description recorded for this reason."))
    if v.json:
        _emit({"command": "unknowns", "calls": len(sites), "unknown": len(unknown),
               "percent": round(100 * len(unknown) / max(len(sites), 1), 1),
               "reasons": [{"reason": reason, "why_unknown": why, "count": len(items),
                            "reason_text": group_text(reason, why),
                            "examples": [{"file": s["file"], "line": s["line"], "col": s["col"],
                                          "caller": s["caller"], "call": s["name"], "certainty": "unknown",
                                          "reason": reason, **receiver_origin.fields(origins.get(id(s)))}
                                         for s in items[:3]]} for (reason, why), items in shown],
               "other_reasons": len(ordered) - len(shown), "other_calls": sum(len(i) for _, i in ordered[args.top:])})
        store.close()
        return 0
    v.say(f"{len(unknown):,} of {len(sites):,} calls are {v.paint('unknown', 'unknown')} "
          f"({100 * len(unknown) / max(len(sites), 1):.1f}%)")
    for (reason, why), items in shown:
        v.say(f"\n{v.paint(f'{len(items):>6,}', 'unknown')}  {receiver_origin.HEADING if why else reason}")
        v.say(v.wrap(group_text(reason, why), 8))
        for s in items[:3]:
            plain, styled = v.place(s["file"], s["line"])
            who = v.short(s["caller"]) if s["caller"] else "(module level)"
            named = f" (parameter {origins[id(s)]['parameter']})" if why else ""
            line = v.wrap(f"e.g. {plain}  {who} calls {s['name']}{named}", 8, 13)
            v.say(line.replace(plain, styled, 1) if v.color else line)
    if len(ordered) > args.top:
        rest = sum(len(items) for _, items in ordered[args.top:])
        v.say(f"\n{rest:,} more in {len(ordered) - args.top} other reasons (--top {len(ordered)} shows them)")
    store.close()
    return 0


# -- audit ------------------------------------------------------------------------------------------------------------------

def cmd_audit(args) -> int:
    from contextcloud.audit import as_text, audit as run_audit
    index_path = Path(args.index_pos) if args.index_pos else _index_path(args)
    client = None
    if args.model_audit or args.model_endpoint or args.model:
        from contextcloud.model_client import configured
        client = configured(args.model_endpoint, args.model)
        if client is None:
            print("The model audit is off: give --model-endpoint and --model, or set CONTEXTCLOUD_MODEL_AUDIT and "
                  "CONTEXTCLOUD_MODEL_AUDIT_MODEL.", file=sys.stderr)
            return 2
    report = run_audit(Path(args.repo), index_path, args.scip_python, model=client,
                       model_again=args.model_again)
    print(json.dumps(report, indent=1, default=str) if args.json else as_text(report))
    return report["exit"]


# -- formats ------------------------------------------------------------------------------------------------------------------

def cmd_formats(args) -> int:
    from contextcloud.formats.contracts import as_text, run as run_formats
    index_path = Path(args.index_pos) if args.index_pos else _index_path(args)
    report = run_formats(Path(args.repo), index_path, args.clang,
                         Path(args.declared) if args.declared else None,
                         Path(args.recorded) if args.recorded else None)
    print(json.dumps(report, indent=1, default=str) if args.json else as_text(report))
    return report["exit"]


# -- serve-mcp ------------------------------------------------------------------------------------------------------------------

def cmd_serve_mcp(args) -> int:
    path = _index_path(args)
    repo = args.repo
    if repo is None and path.is_file():
        from contextcloud.store import Store
        store = Store.read_only(path)
        repo = _meta(store.db, "cli:repo")
        store.close()
    if repo is None:
        print("the repository is not recorded in the index: give --repo PATH (or run `contextcloud index <repo>`)", file=sys.stderr)
        return 2
    try:
        from contextcloud.mcp_server import build_server
    except ImportError:
        print("the MCP server needs the `mcp` package: install with `pip install -e \".[mcp]\"`", file=sys.stderr)
        return 2
    path.parent.mkdir(parents=True, exist_ok=True)
    build_server(Path(repo), path, args.build).run("stdio")
    return 0


# -- the parser ------------------------------------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--index", default=None, metavar="PATH",
                        help="the index file (default: $CONTEXTCLOUD_INDEX, else ./.contextcloud/index.sqlite)")
    view = argparse.ArgumentParser(add_help=False)
    view.add_argument("--long", action="store_true",
                      help="the full output: full dotted names, columns and the whole witness")
    view.add_argument("--json", action="store_true", help="print one JSON object instead of text (keys: docs/cli-json.md)")
    view.add_argument("--no-color", action="store_true", help="no colour or links (also off when piped or NO_COLOR is set)")
    top = argparse.ArgumentParser(prog="contextcloud", description="Which calls in a Python repository are certain, "
                                  "likely or unknown, and what reaches what.")
    sub = top.add_subparsers(dest="command", required=True, metavar="command")

    p = sub.add_parser("index", parents=[common, view], help="build or refresh the index of a repository and say where it is stored")
    p.add_argument("repo")
    p.add_argument("--python", default=None, metavar="PATH",
                   help="the interpreter whose installed packages the code is read against (default: the one running this)")
    p.set_defaults(run=cmd_index)

    p = sub.add_parser("status", parents=[common, view], help="what is indexed, its size, and when")
    p.set_defaults(run=cmd_status)

    p = sub.add_parser("calls", parents=[common, view], help="the callers and callees of a function, each certain, likely or unknown")
    p.add_argument("function", help="a dotted name, or its last words (PyJWT.decode)")
    p.set_defaults(run=cmd_calls)

    p = sub.add_parser("reaches", parents=[common, view], help="does a function reach the protected set: no, certain, likely or unknown")
    p.add_argument("function")
    p.add_argument("--protected", nargs="+", required=True, metavar="NAME_OR_FILE",
                   help="dotted names (functions, classes or modules), comma separated, or a file with one per line")
    p.add_argument("--reverse", action="store_true",
                   help="ask the other way: does the protected set reach the function (a protected function calls it)")
    p.add_argument("--added", action="store_true",
                   help="with --reverse: the function is one an edit adds, not in the index; could the protected set "
                        "run a function of that name")
    p.add_argument("--contract", default=None, metavar="FILE",
                   help="a contract (JSON, docs/cli-json.md; - reads standard input): its statements are checked on "
                        "the index, and the walk uses those that hold")
    p.add_argument("--overlay", action="append", default=[], metavar="PATH=FILE",
                   help="answer as if the repository file PATH (relative to the repository) held the text in FILE. The index "
                        "is read only and nothing is written. May be given more than once.")
    p.set_defaults(run=cmd_reaches)

    p = sub.add_parser("contracts", parents=[common, view],
                       help="check each statement of a contract on the index: holds, broken with a witness, or "
                            "unchecked")
    p.add_argument("--contract", required=True, metavar="FILE",
                   help="the contract, JSON (docs/cli-json.md; - reads standard input)")
    p.set_defaults(run=cmd_contracts)

    p = sub.add_parser("between", parents=[common, view],
                       help="the calls and imports that cross between two modules, packages or names, each certain, likely or unknown")
    p.add_argument("a", help="a module, package, dotted name prefix or repository file path")
    p.add_argument("b", help="another one, not inside the first and not holding it")
    p.add_argument("--all", action="store_true", help="list every edge (by default the first 50 of each list; the counts are always whole)")
    p.set_defaults(run=cmd_between)

    p = sub.add_parser("outline", parents=[common, view], help="the symbols a module, package or file defines, by file and line")
    p.add_argument("x", help="a module, package or repository file path")
    p.add_argument("--all", action="store_true", help="list every symbol (by default the first 50; the count is always whole)")
    p.add_argument("--migrations", action="store_true",
                   help="list Django migration modules in full (by default each migrations package is one summary line)")
    p.set_defaults(run=cmd_outline)

    p = sub.add_parser("why", parents=[common, view], help="the witness for one call: what makes it certain, or why it is not")
    p.add_argument("place", help="file:line or file:line:col, as the repository spells the file")
    p.set_defaults(run=cmd_why)

    p = sub.add_parser("unknowns", parents=[common, view], help="the unknown calls, grouped by reason")
    p.add_argument("--top", type=int, default=10, help="how many reasons to show (default 10)")
    p.set_defaults(run=cmd_unknowns)

    p = sub.add_parser("audit", parents=[common],
                       help="record scip-python's answers as evidence and report any contested call")
    p.add_argument("repo")
    p.add_argument("index_pos", nargs="?", default=None, metavar="index",
                   help="the index file (default: --index, $CONTEXTCLOUD_INDEX, else ./.contextcloud/index.sqlite)")
    p.add_argument("--scip-python", dest="scip_python", default=None,
                   help="the scip-python binary (default: $SCIP_PYTHON, else Context Cloud's tools folder)")
    p.add_argument("--json", action="store_true", help="the report as JSON; `contested` is the MCP tool's answer")
    p.add_argument("--model-audit", action="store_true",
                   help="ask a model to trace each contested call (endpoint and model from the options or "
                        "$CONTEXTCLOUD_MODEL_AUDIT and $CONTEXTCLOUD_MODEL_AUDIT_MODEL); a model's reading, never proof")
    p.add_argument("--model-endpoint", default=None, help="an OpenAI compatible endpoint, e.g. http://127.0.0.1:8888/v1")
    p.add_argument("--model", default=None, help="the model's name at that endpoint")
    p.add_argument("--model-again", action="store_true", help="ask again where a fresh verdict is recorded")
    p.set_defaults(run=cmd_audit)

    p = sub.add_parser("formats", parents=[common],
                       help="C producers and Python readers of one text line, and where producers disagree")
    p.add_argument("repo")
    p.add_argument("index_pos", nargs="?", default=None, metavar="index",
                   help="the index file (default: --index, $CONTEXTCLOUD_INDEX, else ./.contextcloud/index.sqlite)")
    p.add_argument("--clang", default=None, help="the clang binary (default: $CONTEXTCLOUD_CLANG, else clang on the path)")
    p.add_argument("--declared", default=None, help="a formats.toml (default: the repository's own, when it has one)")
    p.add_argument("--recorded", default=None, help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    p.set_defaults(run=cmd_formats)

    p = sub.add_parser("serve-mcp", parents=[common], help="run the MCP server over stdio for Claude Code and other clients")
    p.add_argument("--repo", default=None, help="the repository (default: the one the index was made from)")
    p.add_argument("--build", action="store_true", help="index the whole repository again at start")
    p.set_defaults(run=cmd_serve_mcp)
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    args.view = View(args)
    if args.run.__name__ in READ_COMMANDS:
        return _read_guarded(args.run, args)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
