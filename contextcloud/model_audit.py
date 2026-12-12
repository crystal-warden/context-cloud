"""The model audit of contested calls: a language model traces a contested
call itself and its verdict is kept beside the contest, as a model's reading, never as proof.

Analogy: embeddings just under a threshold are sent to a model. Here the threshold is `contested`
(edge_evidence.py): Context Cloud is certain of a call and another engine names a different definite target. The model
is shown the call site with the lines around it, every candidate definition with its lines, each engine's answer, and
the bindings Context Cloud's certification checked (`edge_evidence.why_certain`), and is asked for a trace and a verdict
in one fixed JSON shape.

**What a verdict can do.** Nothing to the edge. A call's certainty stays what Jedi and certification decided, a
contested call stays `semantic` and contested, and no gate reads a verdict. The verdict is its own kind of evidence, in
its own table (`model_evidence`, never `edge_evidence`, so it can neither make a contest nor end one), under the engine
`model:<model id>`, with the model id, the prompt version, the verdict, the target it named, its trace, the lines it
quoted (each checked against the code), how long it took, and what it was shown. It only adds information beside the
contest: the model agrees with Context Cloud (`context_cloud`), agrees with the other engine (`other`), names a target
neither gave (`neither`), or cannot tell (`cannot_tell`).

**Cannot tell** is recorded when the model says so, when its answer is not the JSON asked for (never retried), when it
names a target the index does not hold, or when none of the lines it quoted is in the code. An endpoint that cannot be
reached, refuses or times out gives no answer: nothing is recorded and the pass stops there, so an absent model is never
read as a verdict.

**Fresh only.** A verdict is shown while the contest it judged is the same (Context Cloud's target and the other
engines' targets), and while every file it was shown still has the text it was shown (`inputs`, by hash). Unlike an
engine's answers, a verdict is kept through a re-read of its file to the same text (a model's answer is dear, and its
guard is its own); one whose call's file has other text now is removed by the next model audit, and a file's removal
takes its verdicts.

**Configuration.** Off by default. An OpenAI compatible endpoint and a model name:
`CONTEXTCLOUD_MODEL_AUDIT=http://127.0.0.1:8888/v1` and `CONTEXTCLOUD_MODEL_AUDIT_MODEL=gemma4` (optionally
`CONTEXTCLOUD_MODEL_AUDIT_KEY`, `CONTEXTCLOUD_MODEL_AUDIT_TIMEOUT` in seconds), or the `audit` command's
`--model-audit` with `--model-endpoint` and `--model`. Requests go to that endpoint only, never through a proxy, one site
at a time. It runs on the saved tier.

    python -m contextcloud audit <repo> <index.sqlite> --model-audit [--model-endpoint URL] [--model NAME]
    python -m contextcloud model-audit <repo> <index.sqlite> [--endpoint URL] [--model NAME] [--again] [--json]

The client that reaches the endpoint is model_client.py, apart from this module: what reads and shows verdicts is
imported by the index itself, which a host may ship into an offline environment, and must import nothing that opens a connection.
"""
from __future__ import annotations

import ast
from contextcloud import pyparse
import hashlib
import json
import os
import re
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

PROMPT_VERSION = "model-audit/1"
ENV_ENDPOINT = "CONTEXTCLOUD_MODEL_AUDIT"
ENV_MODEL = "CONTEXTCLOUD_MODEL_AUDIT_MODEL"
ENV_KEY = "CONTEXTCLOUD_MODEL_AUDIT_KEY"
ENV_TIMEOUT = "CONTEXTCLOUD_MODEL_AUDIT_TIMEOUT"
EVENT = "model_verdict"                 # the edit log's kind for a verdict (events.py)
VERDICTS = ("context_cloud", "other", "neither", "cannot_tell")
WHOLE_FILE_LINES = 150                  # a caller's file this short is shown whole; a longer one around the call
WINDOW = 25                             # lines either side of the call in a longer file
DEFINITION_LINES = 60                   # a definition longer than this is cut
MAX_TOKENS = 2000
ANSWER_KEPT = 6000                      # characters of the raw answer kept with the verdict

MODEL_SCHEMA = """
-- A language model's traced verdict at a contested call (model_audit.py): its own kind of evidence, never read by
-- `contests` or any gate. Keyed like edge_evidence; `sha256` is the call's file as the model was shown it, `inputs` every
-- file it was shown, and `context_cloud`/`others` the contest it judged, so a verdict about another contest or another
-- text is not shown.
CREATE TABLE IF NOT EXISTS model_evidence (
  file           TEXT NOT NULL,
  tier           TEXT NOT NULL CHECK (tier IN ('saved', 'working')),
  line           INTEGER NOT NULL,
  col            INTEGER NOT NULL,
  name           TEXT,
  engine         TEXT NOT NULL,      -- model:<model id>
  model          TEXT NOT NULL,      -- the model id the endpoint answered as
  prompt_version TEXT NOT NULL,
  verdict        TEXT NOT NULL CHECK (verdict IN ('context_cloud', 'other', 'neither', 'cannot_tell')),
  agrees_with    TEXT NOT NULL DEFAULT '[]',   -- JSON: the engines whose target it named, for `other`
  target         TEXT,               -- the target it named (null for cannot_tell)
  target_file    TEXT,
  target_line    INTEGER,
  claimed        TEXT,               -- what it named when that was not taken (cannot_tell): an unknown name, unquoted
  context_cloud  TEXT NOT NULL,      -- the contest it judged: Context Cloud's target
  others         TEXT NOT NULL,      -- and the other engines' targets, JSON [[engine, target], ...]
  trace          TEXT NOT NULL DEFAULT '[]',   -- JSON: its trace, step by step
  quoted         TEXT NOT NULL DEFAULT '[]',   -- JSON: [{file, line, text, verified, found_at}]
  why            TEXT,               -- why cannot_tell
  answer         TEXT,               -- its raw answer, cut
  seconds        REAL,
  usage          TEXT,               -- JSON: the endpoint's token counts
  inputs         TEXT NOT NULL,      -- JSON: {file: sha256} of every file it was shown
  sha256         TEXT NOT NULL,
  recorded_at    TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (file, tier, line, col, engine)
);
"""
COLUMNS = ("file", "tier", "line", "col", "name", "engine", "model", "prompt_version", "verdict", "agrees_with",
           "target", "target_file", "target_line", "claimed", "context_cloud", "others", "trace", "quoted", "why",
           "answer", "seconds", "usage", "inputs", "sha256")


class Unavailable(Exception):
    """The endpoint could not be reached, refused, timed out or gave no completion: no answer, nothing recorded."""


# ----------------------------------------------------------------------------------------------- configuration

def engine_name(model: str) -> str:
    return f"model:{model}"


# ----------------------------------------------------------------------------------------------- what the model is shown

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Sources:
    """The saved files as the index read them: a file whose text on disk is no longer that text is not shown."""

    def __init__(self, db: sqlite3.Connection, root: Path) -> None:
        self.db, self.root = db, Path(root)
        self._texts: Dict[str, Optional[str]] = {}

    def text(self, file: str) -> Optional[str]:
        if file not in self._texts:
            row = self.db.execute("SELECT sha256 FROM files WHERE file = ? AND tier = 'saved'", (file,)).fetchone()
            try:
                text = (self.root / file).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = None
            self._texts[file] = text if row is not None and text is not None and _sha(text) == row[0] else None
        return self._texts[file]

    def lines(self, file: str) -> List[str]:
        return (self.text(file) or "").splitlines()


def numbered(lines: Sequence[str], start: int, end: int) -> str:
    return "\n".join(f"{n:5d}| {lines[n - 1]}" for n in range(max(1, start), min(len(lines), end) + 1))


def _import_spans(text: str) -> List[Tuple[int, int]]:
    try:
        tree = pyparse.parse(text)
    except SyntaxError:
        return []
    return [(node.lineno, node.end_lineno or node.lineno) for node in tree.body
            if isinstance(node, (ast.Import, ast.ImportFrom))]


def definition_span(text: str, line: int) -> Optional[Tuple[int, int, int]]:
    """(first line with its decorators, the def line, the last line) of the def or class at `line`."""
    try:
        tree = pyparse.parse(text)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.lineno == line:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            return start, node.lineno, node.end_lineno or node.lineno
    return None


def candidates(db: sqlite3.Connection, sources: Sources, contest: Dict) -> List[Dict]:
    """Every target named at the site, Context Cloud's first: who named it and each of its definitions in the index
    (a name defined twice has two), with their spans."""
    named: Dict[str, List[str]] = {contest["context_cloud"]["target"]: ["Context Cloud"]}
    for a in contest["engines"]:
        if a["status"] == "definite" and a.get("target") and not a.get("outside"):
            named.setdefault(a["target"], []).append(a["label"])
    out = []
    for target, by in named.items():
        spans = []
        for file, line in db.execute("SELECT file, line FROM symbols WHERE tier = 'saved' AND symbol = ? AND symbol_kind IN "
                                     "('function', 'method', 'class') ORDER BY file, line", (target,)).fetchall():
            text = sources.text(file)
            span = definition_span(text, line) if text is not None else None
            if span is not None:
                spans.append({"file": file, "start": span[0], "line": span[1], "end": span[2]})
        out.append({"target": target, "by": by, "spans": spans})
    return out


def others_of(contest: Dict) -> List[List[str]]:
    """The contest's other side: each engine's definite target inside the repository that differs from Context
    Cloud's, sorted."""
    return sorted([a["engine"], a["target"]] for a in contest["engines"]
                  if a["status"] == "definite" and not a["agrees"] and not a.get("outside") and a.get("target"))


SYSTEM = ("You trace Python calls by reading code. Static analysers disagree about which function one call reaches when "
          "the program runs. Trace the call yourself from the code shown, step by step, following the name at the call "
          "to the value it holds when that line runs, as Python executes the code. Either analyser may be wrong, and "
          "both may be. Reply with only one JSON object, in the shape asked for, and nothing else.")

SHAPE = """{
  "trace": ["one step per item, in the order Python runs the code: the file:line that runs and what the names involved hold at that moment"],
  "target": "the dotted name of the function or class the call reaches when it runs, written as the names above are written, or \\"cannot tell\\"",
  "definition": "file:line of that target's def statement, or null",
  "quoted": [{"file": "a file shown above", "line": 1, "text": "the exact line of code, as shown, that your verdict relies on"}]
}"""


def prompt(db: sqlite3.Connection, sources: Sources, contest: Dict) -> Optional[Tuple[List[Dict], Dict[str, str], List[Dict]]]:
    """The messages for one contested call, the files they show (by hash) and the candidates; None when the call's
    file no longer has the text the index read."""
    file, line = contest["file"], contest["line"]
    text = sources.text(file)
    if text is None:
        return None
    lines = text.splitlines()
    inputs = {file: _sha(text)}
    parts = [f"## The call\n\n{file}:{line}, in `{contest['caller'] or 'the module'}`, the call `{contest['call']}(...)` "
             f"(the callee's name starts at column {contest['col']}, counting from 0)."]
    if len(lines) <= WHOLE_FILE_LINES:
        parts.append(f"### {file}, the whole file (each line starts with its number)\n```python\n"
                     f"{numbered(lines, 1, len(lines))}\n```")
    else:
        start, end = max(1, line - WINDOW), min(len(lines), line + WINDOW)
        imports = [(a, b) for a, b in _import_spans(text) if b < start]
        if imports:
            chunk = "\n".join(numbered(lines, a, b) for a, b in imports)
            parts.append(f"### {file}, its imports\n```python\n{chunk}\n```")
        parts.append(f"### {file}, lines {start} to {end} around the call\n```python\n{numbered(lines, start, end)}\n```")
    parts.append("## The answers")
    parts.append(f"Context Cloud: `{contest['context_cloud']['target']}`, certain. The bindings its certification "
                 "checked:\n" + "\n".join(f"- {reason}" for reason in contest["context_cloud"]["why"]))
    for a in contest["engines"]:
        version = f" ({a['version']})" if a.get("version") else ""
        if a["status"] == "definite":
            said = f"`{a['target']}`" + (" (the same as Context Cloud)" if a["agrees"] else "")
        elif a["status"] == "candidates":
            said = "one of " + ", ".join(f"`{t}`" for t in a.get("targets", []))
        else:
            said = "no target"
        parts.append(f"{a['label']}{version}: {said}.")
    found = candidates(db, sources, contest)
    parts.append("## The candidate definitions")
    for c in found:
        if not c["spans"]:
            parts.append(f"### `{c['target']}` (named by {' and '.join(c['by'])}): its definition is not in the index")
        for span in c["spans"]:
            body = sources.lines(span["file"])
            end = min(span["end"], span["start"] + DEFINITION_LINES - 1)
            inputs[span["file"]] = _sha(sources.text(span["file"]) or "")
            cut = f" (cut at line {end})" if end < span["end"] else ""
            parts.append(f"### `{c['target']}` (named by {' and '.join(c['by'])}), {span['file']}:{span['start']}-"
                         f"{span['end']}{cut}\n```python\n{numbered(body, span['start'], end)}\n```")
    parts.append("## Your answer\n\nTrace the call and reply with only this JSON object:\n" + SHAPE + "\n"
                 "Name a target only when the code shown settles it; otherwise give \"cannot tell\". The target may be one "
                 "of the answers above or neither.")
    return ([{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n\n".join(parts)}],
            dict(sorted(inputs.items())), found)


# ----------------------------------------------------------------------------------------------- reading the answer

def parse(text: str) -> Optional[Dict]:
    """The JSON object in a model's answer (a code fence or a reasoning block around it allowed), or None."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    body = fence.group(1) if fence else text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""
    try:
        value = json.loads(body)
    except ValueError:
        return None
    if not isinstance(value, dict) or "target" not in value:
        return None
    if value["target"] is not None and not isinstance(value["target"], str):
        return None
    if not isinstance(value.get("quoted", []), list):
        return None
    return value


def _norm(text: str) -> str:
    return " ".join(str(text).split())


NUMBER_PREFIX = re.compile(r"^\s*\d+\s*\|\s?")


def check_quotes(sources: Sources, quoted: Sequence) -> List[Dict]:
    """Each quoted line against the code: `verified` when its text is on the line it gives (or within two lines of
    it, or, given a wrong number, once elsewhere in that file), with `found_at` the line where it is."""
    out = []
    for q in quoted or []:
        if not isinstance(q, dict):
            continue
        file, text = str(q.get("file") or ""), NUMBER_PREFIX.sub("", str(q.get("text") or ""))
        try:
            line = int(q.get("line"))
        except (TypeError, ValueError):
            line = None
        want = _norm(text)
        lines = [_norm(l) for l in sources.lines(file)] if sources.text(file) is not None else []
        found_at = None
        if want and lines:
            if line is not None:
                for n in sorted(range(line - 2, line + 3), key=lambda n: abs(n - line)):
                    if 0 < n <= len(lines) and lines[n - 1] and (want == lines[n - 1] or (len(want) >= 8 and want in lines[n - 1])):
                        found_at = n
                        break
            if found_at is None:
                hits = [n for n, l in enumerate(lines, 1) if l and l == want]
                found_at = hits[0] if len(hits) == 1 else None
        out.append({"file": file, "line": line, "text": text.strip(), "verified": found_at is not None,
                    "found_at": found_at})
    return out


def _definition(value) -> Tuple[Optional[str], Optional[int]]:
    match = re.match(r"\s*([^:\s]+):(\d+)", str(value or ""))
    return (match.group(1), int(match.group(2))) if match else (None, None)


def _clean_name(name: str) -> str:
    name = name.strip().strip("`").strip()
    return name[:-2] if name.endswith("()") else name


CANNOT = ("cannot tell", "cannot_tell", "unknown", "can't tell", "none", "null", "")


def judge(answer: str, contest: Dict, found: List[Dict], sources: Sources, db: sqlite3.Connection) -> Dict:
    """The verdict from a model's answer: which side it takes, or cannot tell, with its trace and checked quotes."""
    value = parse(answer)
    if value is None:
        return {"verdict": "cannot_tell", "why": "the answer was not the JSON object asked for", "trace": [],
                "quoted": []}
    trace = value.get("trace")
    trace = [str(step) for step in trace] if isinstance(trace, list) else [str(trace)] if trace else []
    quoted = check_quotes(sources, value.get("quoted") or [])
    out: Dict = {"trace": trace, "quoted": quoted}
    named = _clean_name(value.get("target") or "")
    if named.lower() in CANNOT:
        return {**out, "verdict": "cannot_tell", "why": "the model said it cannot tell"}
    dfile, dline = _definition(value.get("definition"))

    def matches(candidate: Dict) -> bool:
        target = candidate["target"]
        if named != target and not ("." not in named and target.rsplit(".", 1)[-1] == named):
            return False
        if dline is None or not candidate["spans"]:
            return True
        if any((dfile in (None, s["file"])) and s["start"] <= dline <= s["end"] for s in candidate["spans"]):
            return True
        # a line outside the candidate's definitions: another definition of the same name there is another target;
        # any other line (a wrong number) does not unmake the match by name
        return not db.execute("SELECT 1 FROM symbols WHERE tier = 'saved' AND symbol = ? AND line = ?"
                              + (" AND file = ?" if dfile else ""),
                              (target, dline) + ((dfile,) if dfile else ())).fetchone()

    hit = next((c for c in found if matches(c)), None)
    if hit is None:
        known = db.execute("SELECT file, line FROM symbols WHERE tier = 'saved' AND symbol = ? ORDER BY "
                           "(file = ? AND line = ?) DESC, file, line", (named, dfile, dline)).fetchone()
        if known is None:
            return {**out, "verdict": "cannot_tell", "claimed": named,
                    "why": f"it named {named}, which the index does not hold"}
    if not any(q["verified"] for q in quoted):
        return {**out, "verdict": "cannot_tell", "claimed": named,
                "why": "none of the lines it quoted is in the code" if quoted else "it quoted no line of the code"}
    if hit is None:
        return {**out, "verdict": "neither", "target": named, "target_file": dfile or known[0],
                "target_line": dline or known[1]}
    span = next((s for s in hit["spans"] if dline is not None and s["start"] <= dline <= s["end"]),
                hit["spans"][0] if hit["spans"] else None)
    target_file, target_line = (span["file"], span["line"]) if span else (None, None)
    if hit["target"] == contest["context_cloud"]["target"]:
        return {**out, "verdict": "context_cloud", "target": hit["target"], "target_file": target_file,
                "target_line": target_line}
    agrees = sorted(engine for engine, target in others_of(contest) if target == hit["target"])
    return {**out, "verdict": "other", "agrees_with": agrees, "target": hit["target"], "target_file": target_file,
            "target_line": target_line}


# ----------------------------------------------------------------------------------------------- recording and reading

def write(db: sqlite3.Connection, row: Dict) -> None:
    with db:
        db.execute(f"INSERT OR REPLACE INTO model_evidence ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                   tuple(row.get(c) for c in COLUMNS))


def _fresh_inputs(db: sqlite3.Connection, tier: str, inputs: Dict[str, str]) -> bool:
    for file, sha in inputs.items():
        row = db.execute("SELECT sha256 FROM files WHERE file = ? AND tier = ?", (file, tier)).fetchone()
        if row is None or row[0] != sha:
            return False
    return True


RELATION = {"context_cloud": "agrees with Context Cloud", "neither": "names neither answer",
            "cannot_tell": "cannot tell"}


def verdicts(db: sqlite3.Connection, contest: Dict) -> List[Dict]:
    """The models' fresh verdicts at a contested call: about this contest (the same targets on both sides) and about
    the texts the index holds now. An index without the table has none."""
    try:
        rows = db.execute(f"SELECT {', '.join(COLUMNS)}, recorded_at FROM model_evidence WHERE file = ? AND tier = ? "
                          "AND line = ? AND col = ? ORDER BY engine",
                          (contest["file"], contest["tier"], contest["line"], contest["col"])).fetchall()
    except sqlite3.OperationalError:
        return []
    others = others_of(contest)
    out = []
    for values in rows:
        row = dict(zip(COLUMNS + ("recorded_at",), values))
        if row["context_cloud"] != contest["context_cloud"]["target"] or json.loads(row["others"]) != others:
            continue
        inputs = json.loads(row["inputs"])
        if inputs.get(row["file"]) != row["sha256"] or not _fresh_inputs(db, row["tier"], inputs):
            continue
        out.append(as_verdict(row))
    return out


def as_verdict(row: Dict) -> Dict:
    agrees = json.loads(row["agrees_with"] or "[]")
    from contextcloud.edge_evidence import label
    verdict = {"engine": row["engine"], "kind": "model", "model": row["model"], "prompt_version": row["prompt_version"],
               "verdict": row["verdict"], "target": row["target"], "target_file": row["target_file"],
               "target_line": row["target_line"], "agrees_with": agrees, "trace": json.loads(row["trace"] or "[]"),
               "quoted": json.loads(row["quoted"] or "[]"), "seconds": row["seconds"],
               "recorded_at": row.get("recorded_at"), "proof": False}
    if row.get("claimed"):
        verdict["claimed"] = row["claimed"]
    if row.get("why"):
        verdict["why"] = row["why"]
    if row["verdict"] == "other":
        verdict["relation"] = "agrees with " + " and ".join(label(e) for e in agrees)
    else:
        verdict["relation"] = RELATION[row["verdict"]]
    verdict["note"] = verdict_sentence(verdict)
    return verdict


def verdict_sentence(v: Dict) -> str:
    """A verdict in one sentence, said to be a model's reading."""
    who = f"A model's reading, not proof ({v['model']}, prompt {v['prompt_version']})"
    where = f" at {v['target_file']}:{v['target_line']}" if v.get("target_file") and v.get("target_line") else ""
    if v["verdict"] == "cannot_tell":
        said = "it cannot tell" + (f": {v['why']}" if v.get("why") else "")
    elif v["verdict"] == "neither":
        said = f"it names neither answer but {v['target']}{where}"
    else:
        said = f"it {v['relation']}, {v['target']}{where}"
    relied = [q for q in v.get("quoted", []) if q.get("verified")]
    if relied and v["verdict"] != "cannot_tell":
        said += "; it relied on " + ", ".join(f"{q['file']}:{q['found_at']} `{q['text']}`" for q in relied[:3])
    return f"{who}: {said}."


def verdict_lines(v: Dict) -> List[str]:
    """A verdict beside a contest, for a pack or the audit's text: the sentence and the trace, cut."""
    out = [f"  {v['note']}"]
    if v.get("trace"):
        steps = "; ".join(v["trace"])
        out.append(f"    Its trace: {steps[:600]}" + ("..." if len(steps) > 600 else ""))
    return out


def event_words(contest: Dict, v: Dict) -> str:
    """The edit log's words for a verdict."""
    edge = f"{contest['caller'] or 'the module'}'s call to {contest['context_cloud']['target']} at {contest['trace']}"
    return (f"{edge} is contested; a model ({v['model']}, prompt {v['prompt_version']}) traced it and "
            + {"context_cloud": "agrees with Context Cloud",
               "other": v.get("relation", "agrees with the other engine") + f" ({v.get('target')})",
               "neither": f"names neither answer but {v.get('target')}",
               "cannot_tell": "cannot tell" + (f" ({v['why']})" if v.get("why") else "")}[v["verdict"]]
            + ". A model's reading, not proof: Context Cloud's answer stays its verdict.")


# ----------------------------------------------------------------------------------------------- the pass

def audit_contests(db: sqlite3.Connection, root: Path, found: Sequence[Dict], client, events=None,
                   again: bool = False) -> Dict:
    """Ask the model about each contested call in `found` (saved tier), one at a time, and record each verdict. A call
    that already has a fresh verdict from this model and prompt is not asked again unless `again`. `events` (an
    EventLog) records each new verdict. The endpoint failing stops the pass: what was recorded stays, the rest is not
    asked. Returns the report."""
    started = time.perf_counter()
    sources = Sources(db, root)
    report: Dict = {"status": "done", "engine": client.engine, "model": client.model, "prompt_version": PROMPT_VERSION,
                    "endpoint": getattr(client, "url", None), "contested": len(found), "asked": 0, "earlier": 0,
                    "skipped": [], "verdicts": []}
    per_site: List[float] = []
    with db:
        # verdicts about a text the call's file no longer has are never shown again: they go
        report["removed_stale"] = db.execute(
            "DELETE FROM model_evidence WHERE NOT EXISTS (SELECT 1 FROM files f WHERE f.file = model_evidence.file AND "
            "f.tier = model_evidence.tier AND f.sha256 = model_evidence.sha256)").rowcount
    for contest in found:
        if contest["tier"] != "saved":
            report["skipped"].append({"trace": contest["trace"], "why": "the model audit reads the saved tier"})
            continue
        if not again and any(v["engine"] == client.engine and v["prompt_version"] == PROMPT_VERSION
                             for v in verdicts(db, contest)):
            report["earlier"] += 1
            continue
        made = prompt(db, sources, contest)
        if made is None:
            report["skipped"].append({"trace": contest["trace"], "why": "its file changed since the index read it"})
            continue
        messages, inputs, cands = made
        clock = time.perf_counter()
        try:
            answer, usage = client.ask(messages)
        except Unavailable as error:
            report.update(status="unavailable", reason=str(error))
            break
        seconds = round(time.perf_counter() - clock, 2)
        per_site.append(seconds)
        judged = judge(answer, contest, cands, sources, db)
        row = {"file": contest["file"], "tier": "saved", "line": contest["line"], "col": contest["col"],
               "name": contest["call"], "engine": client.engine, "model": client.model,
               "prompt_version": PROMPT_VERSION, "verdict": judged["verdict"],
               "agrees_with": json.dumps(judged.get("agrees_with", [])), "target": judged.get("target"),
               "target_file": judged.get("target_file"), "target_line": judged.get("target_line"),
               "claimed": judged.get("claimed"), "context_cloud": contest["context_cloud"]["target"],
               "others": json.dumps(others_of(contest)), "trace": json.dumps(judged["trace"]),
               "quoted": json.dumps(judged["quoted"]), "why": judged.get("why"), "answer": (answer or "")[:ANSWER_KEPT],
               "seconds": seconds, "usage": json.dumps(usage), "inputs": json.dumps(inputs),
               "sha256": inputs[contest["file"]]}
        write(db, row)
        report["asked"] += 1
        verdict = as_verdict({**row, "recorded_at": None})
        report["verdicts"].append({"site": contest["trace"], "caller": contest["caller"], "call": contest["call"],
                                   "context_cloud": contest["context_cloud"]["target"],
                                   "others": others_of(contest), **verdict})
        if events is not None:
            events.record(EVENT, contest["file"], tier="saved", detail=event_words(contest, verdict))
    report["seconds"] = {"total": round(time.perf_counter() - started, 2), "per_site": per_site,
                         "median": round(statistics.median(per_site), 2) if per_site else None}
    return report


def run(repo: Path, index: Path, client, again: bool = False) -> Dict:
    """The model audit over the contests an index already holds (any engine's), saved tier: the `model-audit` command
    and the MCP tool. The index is not brought up to date (the `audit` command does that)."""
    from contextcloud.edge_evidence import contests
    from contextcloud.store import Store
    store = Store(Path(index))
    try:
        report = audit_contests(store.db, Path(repo).resolve(), contests(store.db, "saved"), client, store.events, again)
        store.db.commit()
        report["contests"] = contests(store.db, "saved")
        return report
    finally:
        store.close()


def report_lines(report: Dict) -> List[str]:
    """The model audit's part of the audit's text."""
    if report.get("status") == "off":
        return []
    head = (f"  Model audit ({report['engine']}, prompt {report['prompt_version']}; a model's reading, never proof, "
            "and Context Cloud's answer is unchanged by it):")
    lines = [head]
    seconds = report.get("seconds", {})
    lines.append(f"    asked about {_n(report['asked'], 'contested call')}"
                 + (f", {report['earlier']} answered earlier and still fresh" if report.get("earlier") else "")
                 + (f"; {seconds['median']} s a call (median), {seconds['total']} s in all" if seconds.get("median")
                    is not None else ""))
    if report.get("status") == "unavailable":
        lines.append(f"    stopped: {report['reason']}. Nothing more was recorded; no answer is taken as a verdict.")
    for skip in report.get("skipped", []):
        lines.append(f"    not asked about {skip['trace']}: {skip['why']}")
    tally: Dict[str, int] = {}
    for v in report.get("verdicts", []):
        tally[v["relation"]] = tally.get(v["relation"], 0) + 1
    if tally:
        lines.append("    " + ", ".join(f"{n} {relation}" for relation, n in sorted(tally.items())) + ".")
    return lines


def _n(n: int, word: str) -> str:
    return f"{n:,} {word if n == 1 else word + 's'}"
