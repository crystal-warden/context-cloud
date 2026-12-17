"""Shared differential helpers for incremental certification and edit-log tests."""
from __future__ import annotations

import random
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional

COLUMNS = "rowid, tier, file, line, kind, target, target_module, resolution, note, candidates"


def _plain(row):
    return list(row) if row is not None else None


def compare(db: sqlite3.Connection, tiers=("saved", "working")) -> Dict:
    """The live index against a full certification of a copy of it: the edges that differ, and the counts."""
    from contextcloud import incremental
    from contextcloud.store import certify_full
    copy = sqlite3.connect(":memory:")
    db.backup(copy)
    counts = {}
    for tier in ("saved", "working"):
        counts[tier] = certify_full(copy, tier)
    live = {row[0]: row for row in db.execute(f"SELECT {COLUMNS} FROM edges")}
    full = {row[0]: row for row in copy.execute(f"SELECT {COLUMNS} FROM edges")}
    copy.close()
    differ = [(live.get(r), full.get(r)) for r in sorted(live.keys() | full.keys())
              if live.get(r) != full.get(r) and (live.get(r) or full.get(r))[1] in tiers]
    totals = {}
    for tier in tiers:
        state = incremental.state_of(db, tier)
        has_rows = db.execute("SELECT 1 FROM files WHERE tier = ? LIMIT 1", (tier,)).fetchone() is not None
        if state is not None and state.ready and has_rows:
            got = state._totals()
            if got != counts[tier]:
                totals[tier] = {"incremental": got, "full": counts[tier]}
    return {"edges": differ, "counts": totals}


class Driver:
    """An index of a workspace driven as the live path drives it, checked after each event."""

    def __init__(self, root: Path, index: Path) -> None:
        from contextcloud.indexer import Indexer
        from contextcloud.store import Store
        self.root = root
        self.store = Store(index)
        self.indexer = Indexer(root, self.store)
        self.open: Dict[str, str] = {}
        self.log: List[Dict] = []
        self.mismatches: List[Dict] = []
        self.version = 1

    def close_all(self) -> None:
        self.store.close()

    def _check(self, event: str, tiers=("saved", "working")) -> None:
        found = compare(self.store.db, tiers)
        from contextcloud import incremental
        modes = {tier: (incremental.state_of(self.store.db, tier).last if incremental.state_of(self.store.db, tier)
                        else None) for tier in tiers}
        entry = {"event": event, "edges_differ": len(found["edges"]), "counts_differ": bool(found["counts"]),
                 "modes": modes}
        self.log.append(entry)
        if found["edges"] or found["counts"]:
            self.mismatches.append({**entry, "edges": [list(map(_plain, pair)) for pair in found["edges"][:12]],
                                    "counts": found["counts"]})

    def index(self) -> None:
        self.indexer.index_all()
        self.store.db.commit()
        self._check("index")

    def save(self, files: Dict[str, Optional[str]]) -> None:
        """Write (or delete, for None) the files and save them as the editor does, checking at `on_saved` and after."""
        changed, deleted = [], []
        for rel, text in files.items():
            path = self.root / rel
            if text is None:
                if path.exists():
                    path.unlink()
                deleted.append(rel)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                changed.append(rel)
        name = f"save {', '.join(sorted(files))}"
        self.indexer.sync_saved(changed, deleted, note=name, on_saved=lambda _info: self._check(name + " (queryable)",
                                                                                                 ("saved",)),
                                evidence_later=True)
        self.store.db.commit()
        self._check(name)

    def type(self, rel: str, text: str) -> None:
        """A buffer's syntax stage then its resolution after a pause (lsp_proxy's live path)."""
        from contextcloud.indexer import _forget_cached_parses
        if rel not in self.open:
            self.indexer.opened(rel, text, self.version)
        self.version += 1
        self.indexer.set_working_syntax(rel, text, self.version)
        self.store.db.commit()
        _forget_cached_parses()
        facts = self.indexer.facts_and_reaches(rel, text, "working")
        self.indexer.write_working(rel, text, facts, self.version)
        self.store.db.commit()
        self.open[rel] = text
        self._check(f"type {rel}")

    def close(self, rel: str) -> None:
        self.indexer.closed(rel, self.version)
        self.store.db.commit()
        self.open.pop(rel, None)
        self._check(f"close {rel}")


def _symbols(db: sqlite3.Connection) -> Dict:
    files = dict(db.execute("SELECT module, file FROM files WHERE tier = 'saved'"))
    functions, classes, methods = [], [], {}
    for symbol, kind in db.execute("SELECT symbol, symbol_kind FROM symbols WHERE tier = 'saved'"
                                   " AND symbol_kind IN ('function', 'class', 'method')"):
        owner, _, short = symbol.rpartition(".")
        if not short.isidentifier() or short.startswith("__"):
            continue
        if kind == "function" and owner in files:
            functions.append((owner, short))
        elif kind == "class" and owner in files:
            classes.append((owner, short))
        elif kind == "method":
            methods.setdefault(owner, []).append(short)
    return {"files": files, "functions": sorted(functions), "classes": sorted(classes), "methods": methods}


def _importable(module: str) -> bool:
    return all(part.isidentifier() for part in module.split("."))


class Edits:
    """Edits of each kind a rule reads, made into a workspace's files by appending code (so the file stays valid)."""

    KINDS = ("rebind", "patch", "override", "base", "star", "all", "shadow", "decorator", "class_read", "function",
             "remove")

    # the edits that change how a class is made (contextcloud/classfacts.py), which certify everything again
    CLASS_KINDS = ("made_class", "metaclass", "model_field", "url_setting")

    def __init__(self, driver: Driver, rng: random.Random) -> None:
        self.driver, self.rng = driver, rng
        self.facts = _symbols(driver.store.db)
        self.n = 0
        self.added: Dict[str, List[str]] = {}

    def _text(self, rel: str) -> str:
        if rel in self.driver.open:
            return self.driver.open[rel]
        path = self.driver.root / rel
        return path.read_text(errors="replace") if path.exists() else ""

    def _append(self, rel: str, chunk: str) -> Dict[str, str]:
        self.added.setdefault(rel, []).append(chunk)
        return {rel: self._text(rel) + chunk}

    def _file(self) -> str:
        return self.rng.choice(sorted(self.facts["files"].values()))

    def make(self, kind: str) -> Dict[str, Optional[str]]:
        self.n += 1
        n, rng, facts = self.n, self.rng, self.facts
        importable = [m for m in facts["files"] if _importable(m)]
        if kind == "rebind" and facts["functions"]:
            module, name = rng.choice(facts["functions"])
            return self._append(facts["files"][module], f"\n\n{name} = {name}\n")
        if kind == "patch" and facts["functions"]:
            module, name = rng.choice([f for f in facts["functions"] if _importable(f[0])] or facts["functions"])
            return self._append(self._file(), f"\n\nimport {module} as _cc_m{n}\n_cc_m{n}.{name} = len\n")
        if kind == "override" and facts["classes"]:
            module, cls = rng.choice([c for c in facts["classes"] if _importable(c[0])] or facts["classes"])
            method = rng.choice(facts["methods"].get(f"{module}.{cls}") or ["run"])
            return self._append(self._file(), f"\n\nfrom {module} import {cls} as _CcBase{n}\n\n\nclass _CcSub{n}(_CcBase{n}):"
                                f"\n    def {method}(self, *a, **k):\n        return None\n")
        if kind == "base" and len(facts["classes"]) > 1:
            (m1, c1), (m2, c2) = rng.sample([c for c in facts["classes"] if _importable(c[0])] or facts["classes"], 2)
            rel = self._file()
            first = (f"\n\nfrom {m1} import {c1} as _CcA{n}\nfrom {m2} import {c2} as _CcB{n}\n\n\nclass _CcK{n}(_CcA{n}):\n"
                     f"    def probe(self):\n        return self.probe_more()\n\n    def probe_more(self):\n        return 1\n")
            out = self._append(rel, first)
            self.pending_base = (rel, first, first.replace(f"class _CcK{n}(_CcA{n})", f"class _CcK{n}(_CcB{n})"))
            return out
        if kind == "star" and importable:
            module = rng.choice(importable)
            return self._append(self._file(), f"\n\nfrom {module} import *\n")
        if kind == "all" and facts["functions"]:
            module, name = rng.choice(facts["functions"])
            return self._append(facts["files"][module], f"\n\n__all__ = [{name!r}]\n")
        if kind == "shadow":
            name = rng.choice(["queue", "calendar", "fractions", "textwrap", "colorsys", "bisect", "shlex"])
            rel = f"{name}.py"
            if (self.driver.root / rel).exists():
                return {rel: None}
            return {rel: "def drain():\n    return 1\n"}
        if kind == "decorator":
            rel = self._file()
            chunk = (f"\n\ndef _cc_target{n}():\n    return 1\n\n\ndef _cc_deco{n}(fn):\n    return _cc_target{n}\n\n\n"
                     f"@_cc_deco{n}\ndef _cc_decorated{n}():\n    return 2\n\n\ndef _cc_use{n}():\n"
                     f"    return _cc_decorated{n}()\n")
            out = self._append(rel, chunk)
            self.pending_rebind = (rel, f"\n\n_cc_target{n} = len\n")
            return out
        if kind == "class_read" and facts["classes"]:
            module, cls = rng.choice([c for c in facts["classes"] if _importable(c[0])] or facts["classes"])
            method = rng.choice(facts["methods"].get(f"{module}.{cls}") or ["run"])
            return self._append(self._file(), f"\n\nfrom {module} import {cls} as _CcR{n}\n\n\ndef _cc_reader{n}(o):\n"
                                f"    return _CcR{n}.{method}(o)\n")
        if kind == "made_class" and facts["classes"]:
            module, cls = rng.choice([c for c in facts["classes"] if _importable(c[0])] or facts["classes"])
            method = rng.choice(facts["methods"].get(f"{module}.{cls}") or ["run"])
            return self._append(self._file(), f"\n\nfrom {module} import {cls} as _CcM{n}\n\n_CcMade{n} = "
                                f"type('_CcMade{n}', (_CcM{n},), {{{method!r}: len}})\n")
        if kind == "metaclass":
            return self._append(self._file(), f"\n\nclass _CcMeta{n}(type):\n    def __new__(mcs, name, bases, attrs):\n"
                                f"        return super().__new__(mcs, name, bases, attrs)\n\n\nclass _CcHeld{n}(metaclass=_CcMeta{n}):"
                                f"\n    def go(self):\n        return self.stop()\n\n    def stop(self):\n        return 1\n")
        if kind == "model_field" and "shop.models" in facts["files"]:
            return self._append("shop/models.py", f"\n\nclass _CcStamped{n}(Pet):\n    state{n} = make_field(choices=[1])\n"
                                f"    when{n} = make_field(related_name='speak')\n")
        if kind == "url_setting":
            return self._append(self._file(), f"\n\nABSOLUTE_URL_OVERRIDES = {{}}\n")
        if kind == "remove":
            have = [rel for rel, chunks in self.added.items() if chunks]
            if have:
                rel = rng.choice(sorted(have))
                chunk = self.added[rel].pop(rng.randrange(len(self.added[rel])))
                text = self._text(rel)
                return {rel: text.replace(chunk, "\n", 1)}
        return self._append(self._file(), f"\n\ndef _cc_new{n}():\n    return {n}\n")

    def follow_up(self) -> Optional[Dict[str, str]]:
        if getattr(self, "pending_base", None):
            rel, old, new = self.pending_base
            self.pending_base = None
            chunks = self.added.get(rel, [])
            if old in chunks:
                chunks[chunks.index(old)] = new
            return {rel: self._text(rel).replace(old, new, 1)}
        if getattr(self, "pending_rebind", None):
            rel, chunk = self.pending_rebind
            self.pending_rebind = None
            return self._append(rel, chunk)
        return None


def edit_series(source: Path, work: Path, steps: int, seed: int, kinds=Edits.KINDS, index: Optional[Path] = None) -> Dict:
    rng = random.Random(seed)
    root = work / "ws"
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(source, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    db_path = work / "index.sqlite"
    for suffix in ("", "-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)
    started = time.monotonic()
    if index is not None:
        shutil.copyfile(index, db_path)
    driver = Driver(root, db_path)
    report = {"source": str(source), "steps": steps, "seed": seed, "events": [], "mismatches": []}
    try:
        if index is None:
            driver.index()
        else:
            driver._check("index (copied)")
        edits = Edits(driver, rng)
        order = list(kinds) + [rng.choice(kinds) for _ in range(max(0, steps - len(kinds)))]
        for kind in order[:steps]:
            for change in (edits.make(kind), edits.follow_up()):
                if not change:
                    continue
                how = rng.random()
                rel = sorted(change)[0]
                if kind == "shadow" or any(text is None for text in change.values()) or how < 0.5:
                    driver.save(change)
                else:
                    driver.type(rel, change[rel])
                    if len(change) > 1:
                        driver.save({k: v for k, v in change.items() if k != rel})
                    if rng.random() < 0.6:
                        driver.save({rel: change[rel]})
                        driver.close(rel)
            for rel in list(driver.open):
                if rng.random() < 0.3:
                    driver.close(rel)
        for rel in list(driver.open):
            driver.close(rel)
    finally:
        driver.close_all()
    report["events"] = driver.log
    report["mismatches"] = driver.mismatches
    report["seconds"] = round(time.monotonic() - started, 1)
    return report


SCRIPT_FILES = {
    "core.py": ("def rate():\n    return 2\n\n\ndef fee():\n    return 3\n\n\nclass Base:\n    def step(self):\n"
                "        return self.inner()\n\n    def inner(self):\n        return 1\n\n\nclass Other:\n"
                "    def inner(self):\n        return 5\n"),
    "use.py": ("from core import rate, Base\nimport core\n\n\ndef total():\n    return rate() + core.fee()\n\n\n"
               "class Child(Base):\n    def run(self):\n        return self.step() + self.inner()\n\n\n"
               "def through(b: Base):\n    return b.inner()\n"),
    "deco.py": ("def target():\n    return 1\n\n\ndef deco(fn):\n    return target\n\n\n@deco\ndef wrapped():\n    return 2\n\n\n"
                "def call():\n    return wrapped()\n"),
    "stars.py": "def shown():\n    return 1\n\n\ndef hidden():\n    return 2\n",
    "reader.py": "from stars import shown\n\n\ndef read():\n    return shown()\n",
}
SCRIPT_EDITS = [
    ("rebind a name", {"core.py": "\n\nrate = len\n"}),
    ("add a patch", {"use.py": "\n\ncore.fee = len\n"}),
    ("add an override in a subclass", {"use.py": "\n\nclass Grand(Child):\n    def inner(self):\n        return 9\n"}),
    ("change a base class", {"use.py": ("\n\nclass Moved(Base):\n    def go(self):\n        return self.inner()\n",
                                        "class Moved(Base):", "class Moved(core.Other):")}),
    ("add a star import", {"reader.py": "\n\nfrom stars import *\n\n\ndef read_all():\n    return hidden()\n"}),
    ("add an __all__ entry", {"stars.py": "\n\n__all__ = ['shown']\n"}),
    ("a module that shadows the standard library", {"queue.py": "def drain():\n    return 1\n"}),
    ("a decorator returning a rebound global", {"deco.py": "\n\ntarget = len\n"}),
    ("a class read", {"use.py": "\n\ndef unbound(o):\n    return Child.run(o)\n"}),
    ("a method added to a base", {"core.py": ("\n\nclass Late(Base):\n    pass\n",)}),
]


def scripted(work: Path) -> Dict:
    report = {"events": [], "mismatches": []}
    for how in ("save", "type"):
        root = work / f"scripted_{how}"
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        for rel, text in SCRIPT_FILES.items():
            (root / rel).write_text(text)
        db_path = work / f"scripted_{how}.sqlite"
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        driver = Driver(root, db_path)
        try:
            driver.index()
            for name, change in SCRIPT_EDITS:
                for rel, spec in change.items():
                    path = root / rel
                    before = path.read_text() if path.exists() else None
                    if isinstance(spec, tuple):
                        chunk = spec[0]
                        after = (before or "") + chunk
                        steps = [after] + ([after.replace(spec[1], spec[2])] if len(spec) == 3 else [])
                    elif before is None:
                        steps = [spec]
                    else:
                        steps = [before + spec]
                    for text in steps:
                        if how == "save" or before is None:
                            driver.save({rel: text})
                        else:
                            driver.type(rel, text)
                            driver.save({rel: text})
                    if how == "type" and rel in driver.open:
                        driver.close(rel)
                    driver.save({rel: before})
        finally:
            driver.close_all()
        report["events"] += driver.log
        report["mismatches"] += driver.mismatches
    return report
