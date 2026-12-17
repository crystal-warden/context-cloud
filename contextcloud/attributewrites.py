"""A call whose receiver is an instance attribute or a getter's return is held (CODING_STANDARD.md, refuse over guess).

Jedi types `self.pet` from the assignments it can type in the methods of the object's class and of its bases, and
`self.get_object()` from the one getter it resolved. The program may change either where no write is named: through code
that sets attributes on an object it is handed (`argparse.Namespace.__init__(h, pet=v)`, `functools.update_wrapper`, a
generated `__init__`), through a class level descriptor or a `del` that uncovers a class attribute, through a method run with
an object of another class (`Other.poke(h)`), through a class made by `type()` or with a metaclass, through a name another
module rebinds, and through writes the index does not record (`setattr` with a `*` argument, the instance dictionary). Three
reviews found about 87 such programs, each of them certain and wrong, and each answer to one shape was another shape. So this
pass does not try to show that every write is seen. It holds the call, under the `written` rule for an attribute and the
`overridden` rule for a getter, whatever the writes look like.

This pass runs after certification and the passes of `unwrap` and `abstractrelations` (`store.certify_full` and
`incremental.State.certify` call `apply`), over the certain calls of a method of a class of the workspace whose callee is a
chain read through the first parameter of a method (a closure or a comprehension counts), through a name the method binds only
to such a read (`pet = self.pet`), or through another name. Every link of the chain counts, an attribute or a getter (a method
called, or a property read). A getter is held only when the class of the object it is read on is known, as for `self`.

A row with this pass's note that no longer qualifies goes back to the certain answer it had, since this pass takes only rows
that are certain. Winning calls back needs a model of every write to instance storage, outside code included, which the text
and the allowlist of `reaches` do not give.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Dict, Optional

from contextcloud import receiverreads, unwrap

NOTE = "written:"
GETTER_NOTE = "overridden:"


class Classes:
    """What the pass reads of the classes of the workspace: which bind a name as a method."""

    def __init__(self, context: unwrap._Context) -> None:
        self.context = context
        self._methods: Optional[Dict[str, set]] = None

    def binds_method(self, cls: str, name: str) -> bool:
        """Whether the class or one of its bases binds the name as a method (a property is one)."""
        if self._methods is None:
            self._methods = {}
            for symbol, kind in self.context.db.execute(
                    f"SELECT DISTINCT symbol, symbol_kind FROM {self.context.sym_view} WHERE symbol_kind = 'method'"):
                owner, _, member = symbol.rpartition(".")
                self._methods.setdefault(owner, set()).add(member)
        return any(name in self._methods.get(c, ()) for c in (self.context.mro(cls) or [cls]))


def _answer(context, classes: Classes, name: str, subject: Optional[str], raw: str):
    """The unknown row of a certain call made through an attribute or a getter, else None."""
    owner = raw.rpartition(".")[0]
    if not subject or owner not in context.classes:
        return None
    for read in receiverreads.reads_of(context, name, subject, classes.binds_method):
        if read.kind == "getter" and read.cls is None:
            continue
        note = GETTER_NOTE if read.kind == "getter" else NOTE
        what = "a getter's return" if read.kind == "getter" else "an instance attribute"
        return ("unknown", (None, None, "unknown", json.dumps([raw]),
                            f"{note} raw {raw}; the receiver is {what} ({read.name}), whose value the program may change where "
                            "the text names no write", None, None, None, None))
    return None


def _restored(raw: str, raw_module: Optional[str]):
    """The row a call goes back to when this pass no longer holds it: the certain answer Jedi gave, which is what the
    certification gave every row this pass takes."""
    return "restored", (raw, raw_module, "semantic", "[]", None, None, None, None, None)


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Run the pass over `tier`; the counts of rows by what they were made."""
    meta = dict(db.execute("SELECT key, value FROM meta"))
    if not meta.get("root"):
        return {}
    context = unwrap._Context(db, tier, meta["root"])
    classes = Classes(context)
    counts: Dict[str, int] = {}
    writes, files = [], set()
    query = ("SELECT rowid, file, name, subject, raw_target, raw_module, " + ", ".join(unwrap.COLUMNS) + " FROM edges WHERE "
             "tier = ? AND kind = 'calls' AND raw_resolution = 'semantic' AND name LIKE '%.%' AND "
             "(resolution = 'semantic' OR note LIKE ? OR note LIKE ?)")
    for rowid, file, name, subject, raw, raw_module, *current in db.execute(
            query, (tier, NOTE + "%", GETTER_NOTE + "%")).fetchall():
        current = tuple(current)
        owned = bool(current[4] and current[4].startswith((NOTE, GETTER_NOTE)))
        answer = _answer(context, classes, name, subject, raw)
        if answer is None:
            if not owned:
                continue
            answer = _restored(raw, raw_module)
        kind, values = answer
        counts[kind] = counts.get(kind, 0) + 1
        if tuple(values) != current:
            writes.append((*values, rowid))
            files.add(file)
    if writes:
        with db:
            db.executemany(unwrap.UPDATE, writes)
        from contextcloud import incremental
        state = incremental.state_of(db, tier)
        if state is not None and state.changed_files is not None:
            state.changed_files |= files
    return counts
