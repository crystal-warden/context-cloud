"""An error, explained from the code map.

A failure arrives as a language-neutral event: the error's kind and message, and its frames (file, line, function,
and the file's content hash at the time of the run when the host knows it). `from_python_output` is the first
adapter. `diagnose` reads the event against the index and returns findings, each `confirmed` (a fact the index or the
event establishes), `candidate` (a possibility supported by names and structure, never asserted) or `unknown` (a
question the evidence cannot settle). A correction is never confirmed: what the learner meant is a candidate at most.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

from contextcloud.indexer import module_name
from contextcloud import pyparse

FRAME = re.compile(r'^  File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<function>.+)$')
ERROR = re.compile(r"^(?P<kind>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning)?): ?(?P<message>.*)$")


# -- the Python adapter

def relative_to_root(path: str, root_text: str) -> Optional[str]:
    """A traceback's file as a workspace path (forward slashes), or None when it is outside the workspace. Windows
    prints `C:\\Users\\...\\typo.py`: slashes are normalized and a drive path is compared without case, as
    Windows compares it (2026-10-16: on Windows every frame looked foreign and no error was explained)."""
    p, r = path.replace("\\", "/"), root_text.replace("\\", "/").rstrip("/")
    drive = re.match(r"^[A-Za-z]:/", p) is not None
    for prefix in (r + "/", "{ws}/"):
        if (p.lower().startswith(prefix.lower()) if drive else p.startswith(prefix)):
            return p[len(prefix):]
    if not p.startswith("/") and not drive and p.endswith(".py"):
        return p
    return None


# The course's test kit (gates/expect.py `raised`, gates/harness.py `load` and `import_failure`) rewraps every exception a
# lesson's test meets as an AssertionError whose words name the learner's error and where in the learner's code it
# came from. The traceback then holds only the harness: the exception that matters is in the message.
KIT_RAISED = re.compile(r"^(?:It|then) raised (?P<kind>[A-Za-z_][\w.]*): (?P<message>.*?)"
                        r"(?: \((?P<file>[^()]+?\.py), line (?P<line>\d+)\))?$")
KIT_FRAME = re.compile(r"^    (?P<file>\S.*?\.py), line (?P<line>\d+), in (?P<function>\S+)$")


def is_harness(rel: Optional[str]) -> bool:
    """The course's own test machinery (gates/__init__.py, expect.py, harness.py, the helper modules): not the learner's
    code and not a lesson's test either. A frame in one says how the failure was reported, never where it came from."""
    if not rel or not rel.startswith("gates/"):
        return False
    base = rel.rsplit("/", 1)[-1]
    return "/" not in rel[len("gates/"):] and not base.startswith("test_")


def enclosing_function(root: Path, rel: str, line: int) -> str:
    """The name a traceback would show for the code at `line`: the innermost function containing it, else `<module>`.
    Empty when the file cannot be read as Python."""
    import ast
    try:
        tree = pyparse.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return ""
    best, span = "<module>", None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= (node.end_lineno or node.lineno):
            if span is None or node.lineno >= span:
                best, span = node.name, node.lineno
    return best


def _frame(path: str, line: int, function: Optional[str], root: Path, root_text: str, hashes) -> Dict:
    rel = relative_to_root(path, root_text)
    harness = is_harness(rel)
    frame = {"file": None if harness else rel, "path": path, "line": line, "function": function}
    if harness:
        frame["harness"] = True
    if frame["function"] is None:
        frame["function"] = enclosing_function(root, rel, line) if rel and not harness else ""
    if rel and not harness and hashes and rel in hashes:
        frame["sha256"] = hashes[rel]
    return frame


def kit_failure(block: List[str], root: Path, root_text: str, hashes) -> Optional[Dict]:
    """The learner's own error inside a kit failure message: its type and words, and the learner's frames, innermost
    last (from the `In your code` list, else the `(file, line N)` the message ends with)."""
    for i, line in enumerate(block):
        m = KIT_RAISED.match(line)
        if not m:
            continue
        frames = []
        for follow in range(i + 1, min(i + 12, len(block))):
            if block[follow].strip() == "In your code":
                for fl in block[follow + 1:]:
                    f = KIT_FRAME.match(fl)
                    if not f:
                        break
                    frames.append(_frame(f["file"], int(f["line"]), f["function"], root, root_text, hashes))
                break
        if not frames and m["file"]:
            frames.append(_frame(m["file"], int(m["line"]), None, root, root_text, hashes))
        return {"kind": m["kind"].rsplit(".", 1)[-1], "message": m["message"], "frames": frames}
    return None


# A SyntaxError names a file and a line but no function: `  File "x.py", line 3`, then the code and the error.
SYNTAX_FRAME = re.compile(r'^  File "(?P<file>[^"]+)", line (?P<line>\d+)$')
GROUP_HEAD = re.compile(r"^\s*\+ (?:Exception Group|Base Exception Group) Traceback")
GROUP_RULE = re.compile(r"^\s*\+[-+ ]*-{3,}[-+ \d]*$")
SYNTAX_KINDS = ("SyntaxError", "IndentationError", "TabError")


def _read_block(rest: List[str], root: Path, root_text: str, hashes):
    """Frames, the error, and the lines of its message, from the lines after a `Traceback` header (or the whole text)."""
    frames, error, block = [], {"kind": "", "message": ""}, []
    for n, line in enumerate(rest):
        m = FRAME.match(line)
        syntax = None if m else SYNTAX_FRAME.match(line)
        if m or syntax:
            m = m or syntax
            frames.append(_frame(m["file"], int(m["line"]), m.groupdict().get("function"), root, root_text, hashes))
            if syntax:
                frames[-1]["function"] = ""
                frames[-1]["syntax"] = True
            continue
        e = ERROR.match(line)
        if e and not line.startswith(" "):
            error = {"kind": e["kind"].rsplit(".", 1)[-1], "message": e["message"]}
            for follow in rest[n:]:
                if follow.startswith(("=====", "-----")) or (not follow.strip() and follow is not line):
                    break
                block.append(follow)
            break
    return frames, error, block


def _unbar(line: str) -> str:
    """A line inside an exception group's report without its margin: `    |   File ...` is `  File ...`."""
    m = re.match(r"^\s*\| ?", line)
    return line[m.end():] if m else line


def _group(lines: List[str], head: int, root: Path, root_text: str, hashes) -> Optional[Dict]:
    """An exception group's report (`+ Exception Group Traceback`): the group's own error and each sub-exception's
    traceback, read apart. The event is the first sub-exception that has a frame in the workspace (else the first);
    the others are listed under `group`, never merged into it."""
    section: List[str] = []
    sections: List[List[str]] = [section]
    for line in lines[head + 1:]:
        if GROUP_RULE.match(line):
            section = []
            sections.append(section)
        elif re.match(r"^\s*\|", line):
            section.append(_unbar(line))
        elif line.strip() and not line.startswith(" "):
            break
    outer = _read_block([l for l in sections[0]], root, root_text, hashes)
    leaves = []
    for sec in sections[1:]:
        at = max((i for i, l in enumerate(sec) if l.startswith("Traceback (most recent call last):")), default=-1)
        frames, error, block = _read_block(sec[at + 1:] if at >= 0 else sec, root, root_text, hashes)
        if error["kind"] and not error["kind"].endswith("ExceptionGroup"):
            leaves.append((frames, error, block))
    if not leaves:
        return None
    chosen = next((l for l in leaves if any(f.get("file") for f in l[0])), leaves[0])
    return {"outer": outer, "leaves": leaves, "chosen": chosen}


def from_python_output(text: str, root: Path, hashes: Optional[Dict[str, str]] = None, command: str = "") -> Dict:
    """The event for the last traceback in a program's output. Frames outside the workspace (the standard library,
    the toolchain) keep their path and `file: None`, so the learner's own frames are the ones with a file. A failure
    the course's test kit rewrapped is read through the wrapper: the event is the learner's error, with the
    learner's frames, and the harness's own frames are marked `harness` and carry no file. A SyntaxError, which has
    no `Traceback` header when it ends a program, is read from its `File "x", line N` frame; an exception group is read
    as its sub-exceptions, the first with a frame in the workspace being the event and all of them listed in `group`."""
    lines = text.replace("\r\n", "\n").splitlines()
    start = max((i for i, l in enumerate(lines) if l.startswith("Traceback (most recent call last):")), default=-1)
    root_text = str(root.resolve())
    head = max((i for i, l in enumerate(lines) if GROUP_HEAD.match(l)), default=-1)
    grouped = _group(lines, head, root, root_text, hashes) if head >= 0 and head > start else None
    if grouped:
        frames, error, block = grouped["chosen"]
        # A sub-exception made in place (`ExceptionGroup("...", [ValueError("x")])`) was never raised, so it has no
        # traceback of its own: the line in the workspace is where the group itself was raised.
        if not any(f.get("file") for f in frames):
            frames = grouped["outer"][0]
        outer_error = grouped["outer"][1]
        group = {"message": f"{outer_error['kind']}: {outer_error['message']}".strip(": "),
                 "errors": [{"kind": e["kind"], "message": e["message"],
                             **({"site": f"{[f for f in fr if f.get('file')][-1]['file']}:{[f for f in fr if f.get('file')][-1]['line']}"}
                                if any(f.get("file") for f in fr) else {})} for fr, e, _b in grouped["leaves"]]}
    else:
        frames, error, block = _read_block(lines[start + 1:] if start >= 0 else lines, root, root_text, hashes)
        group = None
    event = {"language": "python", "origin": "stderr", "command": command, "error": error, "frames": frames}
    if group:
        event["group"] = group
    kit = kit_failure(block, root, root_text, hashes) if error["kind"] in ("AssertionError", "Missing") else None
    if kit:
        event["wrapped"] = error["kind"]
        event["error"] = {"kind": kit["kind"], "message": kit["message"]}
        event["frames"] = frames + kit["frames"]
    return event


def has_failure(text: str) -> bool:
    """True when the output holds something `from_python_output` can read: a traceback, an exception group's report, or a
    SyntaxError that ended the program (a `File "x", line N` frame followed by the error)."""
    if "Traceback (most recent call last):" in text or re.search(r"^\s*\+ (?:Base )?Exception Group Traceback", text, re.M):
        return True
    lines = text.replace("\r\n", "\n").splitlines()
    return any(SYNTAX_FRAME.match(l) for l in lines) and any(
        (e := ERROR.match(l)) and e["kind"] in SYNTAX_KINDS and not l.startswith(" ") for l in lines)


# -- the index, read for diagnosis

class Facts:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.files = dict(db.execute("SELECT file, module FROM files WHERE tier = 'saved'").fetchall())
        self.modules = set(self.files.values())

    def symbol(self, symbol: str) -> Optional[tuple]:
        return self.db.execute("SELECT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol = ?",
                               (symbol,)).fetchone()

    def module_level(self, name: str) -> List[tuple]:
        """Definitions of `name` at the top of some module: `mod.name` for a module `mod`."""
        rows = self.db.execute("SELECT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol GLOB ? "
                               "AND symbol_kind IN ('function', 'class', 'variable')", (f"*.{name}",)).fetchall()
        return [r for r in rows if r[0].rsplit(".", 1)[0] in self.modules and not r[2].startswith("gates/")]

    def names_in(self, prefix: str) -> List[tuple]:
        """Names declared directly in a module or a function: `prefix.name`, one level down."""
        rows = self.db.execute("SELECT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol GLOB ?",
                               (f"{prefix}.*",)).fetchall()
        return [r for r in rows if "." not in r[0][len(prefix) + 1:]]

    def imports(self, module: str) -> List[tuple]:
        """(name bound, target, target module, line) for each import in a module's file."""
        files = [f for f, m in self.files.items() if m == module]
        return self.db.execute(
            f"SELECT name, target, target_module, line FROM edges WHERE tier = 'saved' AND kind = 'imports' "
            f"AND file IN ({','.join('?' * len(files))})", files).fetchall() if files else []

    def imported_modules(self, module: str) -> set:
        out = set()
        for _name, target, target_module, _line in self.imports(module):
            for t in (target_module, target):
                if t:
                    # the longest indexed module the target names
                    best = max((m for m in self.modules if t == m or t.startswith(m + ".")), key=len, default=None)
                    if best:
                        out.add(best)
        return out

    def is_package(self, module: str) -> bool:
        return any(m == module and f.endswith("__init__.py") for f, m in self.files.items())


def distance(a: str, b: str) -> int:
    """Edit distance, case folded: `untis` and `units` are 2 apart."""
    a, b = a.lower(), b.lower()
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similar(name: str, others) -> List[str]:
    return sorted({o for o in others if o != name and len(o) >= 3 and distance(name, o) <= 2})


def close_matches(name: str, others, limit: int = 3) -> List[str]:
    """Names spelled like `name`: within two edits, or close by difflib's ratio (`dispostion` for `disposition`, `rowz` for
    `rows`), nearest first. A possibility to compare, never a correction."""
    pool = {o for o in others if o != name and len(o) >= 3}
    ratio = lambda o: difflib.SequenceMatcher(None, name.lower(), o.lower()).ratio()
    near = {o for o in pool if distance(name, o) <= 1 or (distance(name, o) <= 2 and ratio(o) >= 0.75) or ratio(o) >= 0.75}
    return sorted(near, key=lambda o: (-ratio(o), o))[:limit]


def site(file: str, line: int) -> str:
    return f"{file}:{line}"


# -- diagnosis

HINT = re.compile(r"Did you mean: '([^']+)'\?")


def _python_hint(event: Dict, findings: List[Dict]) -> None:
    """Python's own `Did you mean: 'x'?` is a candidate like any other: the possibility is Python's, from the run, and it
    is not confirmed against the map. When a candidate for the same name is already there, it says so; otherwise one is added."""
    kind, message = event["error"]["kind"], event["error"]["message"]
    hint = HINT.search(message)
    miss = (re.match(r"name '(\w+)' is not defined", message) or re.match(r"cannot import name '(\w+)'", message)
            or re.match(r"module '[\w.]+' has no attribute '(\w+)'", message))
    obj = re.match(r"'\w+' object has no attribute '(\w+)'", message)
    if not hint or kind not in ("NameError", "ImportError", "AttributeError") or not (miss or obj):
        return
    if any(f["claim"] == "stale" for f in findings):
        return      # the file changed after the run: what Python suggested then may already have been acted on
    subject, claim = (miss or obj)[1], ("similar_name" if miss else "similar_attribute")
    for f in findings:
        if f["outcome"] == "candidate" and f["claim"] == claim and f.get("subject") == subject and f.get("name") == hint[1]:
            f["note"] = "Python suggests it too"
            return
    findings.append({"outcome": "candidate", "claim": claim, "subject": subject, "name": hint[1],
                     "note": "Python's own suggestion from the run; the code map has not checked it"})


def _inside(event: Dict, db: sqlite3.Connection) -> Optional[Dict]:
    """D3 O1: the innermost frame, when it is in an installed package or the standard library, named with its
    distribution and version, and the learner's line that called into it. The code map does not read inside, so the
    finding is `unknown`: it says where the failure happened, not why."""
    frames = event.get("frames") or []
    if not frames or frames[-1].get("file") or frames[-1].get("harness") or not frames[-1].get("path"):
        return None
    last = frames[-1]
    path = last["path"].replace("\\", "/")
    try:
        real = os.path.realpath(last["path"]).replace("\\", "/")   # the index keeps folders resolved (/tmp, /private/tmp)
    except (OSError, ValueError):
        real = path
    try:
        rows = db.execute("SELECT name, version, location, tops FROM environment").fetchall()
        meta = dict(db.execute("SELECT key, value FROM meta"))
    except sqlite3.OperationalError:
        return None
    place = None
    for name, version, location, tops in rows:
        prefix = location.replace("\\", "/").rstrip("/") + "/"
        hit = next((p for p in (path, real) if p.startswith(prefix)), None)
        if hit:
            rel = hit[len(prefix):]
            if rel.split("/", 1)[0].removesuffix(".py") in json.loads(tops):
                place = (f"{name} {version}", name, version, rel, "Context Cloud does not read inside installed packages")
                break
    if place is None and meta.get("environment"):
        for folder in json.loads(meta["environment"]).get("stdlib_dirs", []):
            prefix = folder.replace("\\", "/").rstrip("/") + "/"
            hit = next((p for p in (path, real) if p.startswith(prefix)), None)
            if hit:
                version = meta.get("python_version", "")
                place = (f"Python {version}'s standard library", "python", version, hit[len(prefix):],
                         "Context Cloud does not read inside it")
                break
    if place is None:
        return None
    label, name, version, rel, boundary = place
    own = [f for f in frames if f.get("file")]
    called = f", called from {own[-1]['file']}:{own[-1]['line']}" if own else ""
    function = f", in {last['function']}" if last.get("function") else ""
    return {"outcome": "unknown", "claim": "inside_package", "subject": name, "version": version,
            "site": f"{rel}:{last['line']}", "reason": f"raised inside {label} ({rel}:{last['line']}{function}){called}; "
                                                       f"{boundary}, so why it failed there is not in the code map"}


def diagnose(event: Dict, root: Path, db: sqlite3.Connection) -> List[Dict]:
    findings = _diagnose(event, root, db)
    inside = _inside(event, db)
    if inside:
        findings.insert(1 if findings and findings[0]["claim"] == "raised_at" else 0, inside)
    _python_hint(event, findings)
    errors = (event.get("group") or {}).get("errors", [])
    if len(errors) > 1:
        # One finding explains one exception; the run raised several, each with its own cause.
        others = "; ".join(f"{e['kind']}: {e['message']}" + (f" at {e['site']}" if e.get("site") else "") for e in errors)
        findings.append({"outcome": "unknown", "claim": "cause", "reason":
                         f"the run raised a group of {len(errors)} exceptions ({others}); the findings above explain the first "
                         "with a line in your code, and the rest have causes of their own that the code map has not explained"})
    return findings


def _diagnose(event: Dict, root: Path, db: sqlite3.Connection) -> List[Dict]:
    facts = Facts(db)
    findings: List[Dict] = []
    add = lambda outcome, claim, **kw: findings.append({"outcome": outcome, "claim": claim, **kw})
    own = [f for f in event["frames"] if f.get("file")]
    if event.get("wrapped"):
        # Read through the kit: the learner's own frames are the ones outside the lesson's tests.
        own = [f for f in own if not f["file"].startswith("gates/")]
    kind, message = event["error"]["kind"], event["error"]["message"]
    frame, module = None, None
    if not own:
        if any(f.get("harness") for f in event["frames"]) or event.get("wrapped"):
            add("unknown", "cause", reason="the lesson's test reported this failure without naming a line of your code")
        else:
            add("unknown", "cause", reason="no frame of the traceback is in the workspace")
        # What the error's own words name (a module, a signature) can still be checked against the map; what needs the
        # line it came from (a name in scope) cannot.
    else:
        frame = own[-1]
        add("confirmed", "raised_at", site=site(frame["file"], frame["line"]),
            **({"function": frame["function"]} if frame.get("function") else {}))

        # A file that changed after the run says nothing about the run: its names are not read from the index.
        stale = sorted({f["file"] for f in own if f.get("sha256") and (root / f["file"]).exists()
                        and hashlib.sha256((root / f["file"]).read_bytes()).hexdigest() != f["sha256"]})
        for file in stale:
            add("unknown", "stale", subject=file, reason="the file changed after this run")
        if frame["file"] in stale:
            return findings

        module = module_name(frame["file"])

        if kind in SYNTAX_KINDS:
            # Python could not read the file at all: what it says is the whole explanation, and the map reads nothing it cannot.
            add("unknown", "cause", reason=f"Python could not read {frame['file']} at line {frame['line']}: {message}; the code map "
                                           "cannot say more about a file Python itself cannot read")
            return findings

        # A file the map could read only in part cannot show that a name is missing from it.
        unread = db.execute("SELECT error_nodes FROM files WHERE tier = 'saved' AND file = ?", (frame["file"],)).fetchone()
        if unread and unread[0]:
            add("unknown", "cause", reason=f"part of {frame['file']} could not be read by the code map ({unread[0]} syntax "
                                           "problems), so what it defines cannot be checked")
            return findings

    if kind == "NameError" and module is None:
        return findings
    if kind == "NameError" and (m := re.match(r"name '(\w+)' is not defined", message)):
        name = m[1]
        scope = f"{module}.{frame['function']}" if frame.get("function") not in ("<module>", "", None) else module
        if not facts.symbol(f"{module}.{name}") and not facts.symbol(f"{scope}.{name}"):
            add("confirmed", "not_defined", subject=name, module=module)
        elsewhere = [r for r in facts.module_level(name) if r[0].rsplit(".", 1)[0] != module]
        if elsewhere and not any(n == name for n, *_ in facts.imports(module)):
            add("confirmed", "not_imported", subject=name, module=module)
        for symbol, _kind, file, line in elsewhere:
            add("confirmed", "defined_at", subject=name, site=site(file, line))
            add("candidate", "import_from", subject=name, module=symbol.rsplit(".", 1)[0])
        visible = {r[0].rsplit(".", 1)[-1]: r for r in facts.names_in(module) + (facts.names_in(scope) if scope != module else [])}
        for other in close_matches(name, visible):
            _s, _k, file, line = visible[other]
            add("confirmed", "defined_at", subject=other, site=site(file, line))
            add("candidate", "similar_name", subject=name, name=other, site=site(file, line))
        if not any(f["claim"] == "similar_name" for f in findings):
            # nothing close in this module: a module-level name of another module, spelled like it
            elsewhere_names = {}
            for symbol in facts.db.execute("SELECT symbol, file, line FROM symbols WHERE tier = 'saved' AND symbol_kind IN "
                                           "('function', 'class', 'variable') AND file NOT LIKE 'gates/%'"):
                if symbol[0].rsplit(".", 1)[0] in facts.modules and symbol[0].rsplit(".", 1)[0] != module:
                    elsewhere_names.setdefault(symbol[0].rsplit(".", 1)[-1], symbol)
            for other in close_matches(name, elsewhere_names):
                symbol = elsewhere_names[other]
                add("confirmed", "defined_at", subject=other, site=site(symbol[1], symbol[2]))
                add("candidate", "similar_name", subject=name, name=other, site=site(symbol[1], symbol[2]))
                add("candidate", "import_from", subject=other, module=symbol[0].rsplit(".", 1)[0])
        return findings

    m = (re.match(r"cannot import name '(\w+)' from '([\w.]+)'", message) if kind == "ImportError" else
         re.match(r"module '([\w.]+)' has no attribute '(\w+)'", message) if kind == "AttributeError" else None)
    if m:
        name, target = (m[1], m[2]) if kind == "ImportError" else (m[2], m[1])
        defined = facts.symbol(f"{target}.{name}")
        if defined:
            add("confirmed", "defined_at", subject=name, site=site(defined[2], defined[3]))
            # The name exists, so its absence is not the failure: an import cycle through the module is.
            if module and module in facts.imported_modules(target) and target in facts.imported_modules(module):
                pair = ",".join(sorted({module, target}))
                add("confirmed", "import_cycle", subject=pair)
                add("candidate", "circular_import", subject=pair)
            else:
                add("unknown", "cause", reason=f"{target} defines {name}; why it was not available at run time is not in the code map")
            return findings
        # `module 'qdesk' has no attribute 'rules'` while qdesk/rules.py exists: the submodule was never imported.
        # Saying qdesk lacks rules would be false.
        sub = f"{target}.{name}"
        if sub in facts.modules:
            file = next(f for f, mod in facts.files.items() if mod == sub)
            add("confirmed", "module_at", subject=sub, site=site(file, 1))
            add("candidate", "import_module", subject=sub)
            return findings
        if target in facts.modules:
            add("confirmed", "module_lacks", subject=name, module=target)
        for symbol, _kind, file, line in facts.module_level(name):
            home = symbol.rsplit(".", 1)[0]
            add("confirmed", "defined_at", subject=name, site=site(file, line))
            add("candidate", "import_from", subject=name, module=home)
            if facts.is_package(target) and home.startswith(target + "."):
                add("candidate", "reexport", subject=name, module=target)
        if target in facts.modules:
            inside = {r[0].rsplit(".", 1)[-1]: r for r in facts.names_in(target)
                      if r[1] in ("function", "class", "variable")}
            for other in close_matches(name, inside):
                _s, _k, file, line = inside[other]
                add("confirmed", "defined_at", subject=other, site=site(file, line))
                add("candidate", "similar_name", subject=name, name=other, site=site(file, line))
        return findings

    if kind == "ModuleNotFoundError" and (m := re.match(r"No module named '([\w.]+)'", message)):
        top = m[1].split(".")[0]
        tops = {mod.split(".")[0] for mod in facts.modules}
        if top not in tops:
            add("confirmed", "module_absent", subject=top)
            for other in similar(top, tops):
                add("candidate", "similar_module", subject=top, name=other)
        else:
            # The package is the workspace's own: a missing submodule of it is a module its folder does not hold.
            full = m[1]
            parent = full.rsplit(".", 1)[0] if "." in full else None
            if full not in facts.modules and parent in facts.modules and facts.is_package(parent):
                add("confirmed", "module_absent", subject=full)
                siblings = {mod for mod in facts.modules if mod.rsplit(".", 1)[0] == parent and mod != parent}
                for other in close_matches(full.rsplit(".", 1)[-1], {s.rsplit(".", 1)[-1] for s in siblings}):
                    add("candidate", "similar_module", subject=full, name=f"{parent}.{other}")
        return findings

    if kind == "AttributeError" and (m := re.match(r"'(\w+)' object has no attribute '(\w+)'", message)):
        cls, attr = m[1], m[2]
        for symbol, _kind, file, line in facts.module_level(cls):
            if _kind != "class":
                continue
            add("confirmed", "defined_at", subject=cls, site=site(file, line))
            members = {r[0].rsplit(".", 1)[-1]: (r[2], r[3]) for r in facts.names_in(symbol) if r[1] in ("method", "function")}
            for name, file_, line_ in db.execute(
                    "SELECT name, file, line FROM edges WHERE tier = 'saved' AND kind = 'writes_attribute' AND subject GLOB ? "
                    "ORDER BY line", (f"{symbol}.*",)):
                members.setdefault(name, (file_, line_))
            for other in close_matches(attr, members):
                add("candidate", "similar_attribute", subject=attr, name=other, site=site(*members[other]))
        return findings

    if kind == "TypeError" and (m := re.match(r"([\w.<>]+)\(\) (missing \d+ required|takes \d+ positional|got an unexpected keyword)", message)):
        # `Lot.held()` names its class: the qualifier narrows which `held` was called. `f.<locals>.g` is a function in a function.
        parts = [p for p in m[1].split(".") if p != "<locals>"]
        name, qualifier = parts[-1], ".".join(parts[-2:]) if len(parts) > 1 else parts[-1]
        defs = [r for r in db.execute("SELECT symbol, symbol_kind, file, line FROM symbols WHERE tier = 'saved' AND symbol GLOB ? "
                                      "AND symbol_kind IN ('function', 'method') AND file NOT LIKE 'gates/%'", (f"*.{qualifier}",))]
        if len(defs) == 1:
            symbol, _kind, file, line = defs[0]
            params = [r[0].rsplit(".", 1)[-1] for r in db.execute(
                "SELECT symbol FROM symbols WHERE tier = 'saved' AND symbol GLOB ? AND symbol_kind = 'parameter' ORDER BY line, col",
                (f"{symbol}.*",)) if "." not in r[0][len(symbol) + 1:]]
            add("confirmed", "signature", subject=qualifier, site=site(file, line), params=params)
        else:
            add("unknown", "cause", reason=f"{len(defs)} functions are named {qualifier}; which one was called is not settled")
        return findings

    if frame is None:
        return findings
    article = "an" if kind[:1].lower() in "aeiou" else "a"
    add("unknown", "cause", reason=f"{article} {kind} says what failed, not why; the code map has no fact that settles it")
    return findings
