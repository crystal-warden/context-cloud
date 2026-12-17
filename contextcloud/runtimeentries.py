"""The functions Django's runtime calls that no call statement names, written into `framework_entries` beside the URLconf's rows.

`urlconf.py` records what the URLconf and settings text says. This module records what Django does when a signal is sent, a
management command runs, the admin builds a page, a model or a form is saved or validated, and the apps load. It runs after
`urlconf.apply` (`store.certify_full` and `incremental.State.certify` call `apply`), because the management commands and the
`ready` methods start from the INSTALLED_APPS rows that pass wrote. Each reader is a module of its own, and each writes its own kinds:

    signal_receiver, signal_send    signalentries.py
    management_command, app_ready   commandentries.py
    admin_hook                      adminentries.py
    model_hook, form_hook           modelformentries.py

The columns mean what `urlconf.SCHEMA` says for a row of that kind, with `declared_by` the way Django comes to call the function
(the method's name for a hook), `pattern` the thing it is about (a signal, a command, a class) and `route_name` a sender or a
model. `reached` is `likely` on every row: the text shows what Django would call, and never that the action happens. The pass
replaces only these kinds, so the URLconf's rows and any other pass's rows stay as they are, and only the saved tier is read.

`calls` shows a row as a caller of its target (`entries_to`) and a `signal_send` as an edge from the function that sends to each
receiver of the signal whose sender can be the send's (`signal_callees`, `signal_links`), and `reaches` walks the same edge and
takes each target as run by Django (`targets`).
"""
from __future__ import annotations

import json
import sqlite3
from typing import Dict, List, Optional, Tuple

from contextcloud import adminentries, commandentries, modelformentries, signalentries, signalsenders, unwrap
from contextcloud.entryreading import Reading
from contextcloud.signalscope import ModelIndex
from contextcloud.urlconf import INSERT, allow_kinds

# The kinds of row this module writes and replaces.
KINDS = ("signal_receiver", "signal_send", "management_command", "app_ready", "admin_hook", "model_hook", "form_hook")
# The kinds whose target Django runs on its own. A `signal_send` row's target is a workspace function that runs by the call
# graph already, so it is not one of these.
RUN_BY_DJANGO = tuple(kind for kind in KINDS if kind != "signal_send")
# The `meta` key that holds what a pass could not read (a list of {pass, symbol, what, why}), so a reader of the index can see it.
UNREAD_META = "runtime_entries_unread"
# The `meta` key that holds every model class whose cascade is known (a list of dotted names: the workspace's models, and the
# installed packages' when every installed app is read), which a send that names a set of senders is matched against
# (signalsenders.py, modelgraph.py `known_models`).
MODELS_META = "runtime_entries_models"

WHY = {
    "signal_receiver": "Django runs it when the signal is sent; no call statement names it",
    "management_command": "Django runs it when `manage.py` runs this command; no call statement names it",
    "app_ready": "Django runs it once while it loads the installed apps; no call statement names it",
    "admin_hook": "the Django admin runs it when a person uses the admin page for the model; no call statement names it",
    "model_hook": "Django runs it when a model instance is saved, validated or shown; no call statement names it",
    "form_hook": "Django runs it when the form is validated or saved; no call statement names it",
}
HOW = {
    "receiver": "@receiver", "connect": "connect", "handle": "handle", "add_arguments": "add_arguments", "ready": "ready",
    "hook": "hook", "action": "admin action", "list_display": "list_display", "readonly_fields": "readonly_fields",
}


def _uses_django(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM edges WHERE tier = 'saved' AND kind = 'imports' AND raw_target LIKE 'django%' LIMIT 1"
                      ).fetchone() is not None


def apply(db: sqlite3.Connection, tier: str) -> Dict[str, int]:
    """Rewrite the rows of this module's kinds for `tier`; the counts of rows by kind. Only the saved tier holds any."""
    if tier != "saved":
        return {}
    allow_kinds(db)
    root = dict(db.execute("SELECT key, value FROM meta")).get("root")
    rows: List[dict] = []
    unread: List[dict] = []
    model_classes: List[str] = []
    if root and _uses_django(db):
        installed = [target for (target,) in db.execute(
            "SELECT target FROM framework_entries WHERE tier = 'saved' AND kind = 'installed_app' ORDER BY file, line")]
        reading = Reading(unwrap._Context(db, tier, root), installed)
        for reader in (signalentries, commandentries, adminentries, modelformentries):
            rows += reader.read(reading)
        unread = reading.unread
        model_classes = reading.model_classes if reading.model_classes is not None else ModelIndex(reading).all_models()
    counts: Dict[str, int] = {}
    values = []
    for entry in rows:
        counts[entry["kind"]] = counts.get(entry["kind"], 0) + 1
        values.append((entry["file"], tier, entry["line"], entry["kind"], entry["module"], entry["declared_by"], entry["pattern"],
                       entry["route_name"], entry["target"], json.dumps(entry["may_run"]), entry["reached"]))
    with db:
        db.execute("DELETE FROM framework_entries WHERE tier = ? AND kind IN (%s)" % ",".join("?" * len(KINDS)), (tier, *KINDS))
        db.executemany(INSERT, values)
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (UNREAD_META, json.dumps(unread)))
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (MODELS_META, json.dumps(model_classes)))
    return counts


# -- what the commands read ----------------------------------------------------------------------------------------------------

_COLUMNS = "file, line, kind, module, declared_by, pattern, route_name, target, may_run"


def _select(db: sqlite3.Connection, where: str, parameters: tuple) -> List[dict]:
    try:
        cursor = db.execute(f"SELECT {_COLUMNS} FROM framework_entries WHERE tier = 'saved' AND {where} ORDER BY file, line",
                            parameters)
    except sqlite3.OperationalError:      # an index written before this table existed
        return []
    names = [name.strip() for name in _COLUMNS.split(",")]
    found_rows = [dict(zip(names, found)) for found in cursor]
    for entry in found_rows:
        entry["may_run"] = json.loads(entry["may_run"]) if entry["may_run"] else []
    return found_rows


def entries_to(db: sqlite3.Connection, function: str) -> List[dict]:
    """The ways Django runs `function` without a call statement: where it is registered or defined (`file`, `line`), the `kind`,
    how (`declared_by`), what it is about (`about`, a signal, a command, a class), a `sender` or `model` where one is known,
    `certainty` (always `likely`), `why` in a sentence, and for a signal receiver the workspace functions that send the signal
    (`sent_by`)."""
    kinds = ",".join("?" * len(RUN_BY_DJANGO))
    found = []
    kept = None
    for entry in _select(db, f"kind IN ({kinds}) AND target = ?", (*RUN_BY_DJANGO, function)):
        item = {"file": entry["file"], "line": entry["line"], "kind": entry["kind"], "declared_by": entry["declared_by"],
                "about": entry["pattern"], "sender": entry["route_name"] if entry["kind"] == "signal_receiver" else None,
                "model": entry["route_name"] if entry["kind"] == "admin_hook" else None, "certainty": "likely",
                "why": WHY[entry["kind"]], "sent_by": [], "called_from": None, "unserved_site": None, "unserved_basis": None}
        details = entry["may_run"] if isinstance(entry["may_run"], dict) else {}
        if entry["kind"] == "admin_hook" and details.get("super_from"):
            item["called_from"] = details["super_from"]
            item["why"] = f"called through super() from {details['super_from']}"
        if entry["kind"] == "admin_hook" and details.get("unserved_site"):
            item["unserved_site"] = details["unserved_site"]
            item["why"] += f", but no URLconf serves the admin site {details['unserved_site']}, so no person reaches the page"
            if details.get("unserved_basis"):
                item["unserved_basis"] = details["unserved_basis"]
                item["why"] += f" ({details['unserved_basis']}, so any URLconf that binds urlpatterns was counted)"
        if entry["kind"] == "signal_receiver":
            kept = signal_links(db)[0] if kept is None else kept
            item["sent_by"] = sorted({send["target"] for send, receiver in kept
                                      if receiver["target"] == entry["target"] and receiver["file"] == entry["file"]
                                      and receiver["line"] == entry["line"] and send["pattern"] == entry["pattern"]})
        found.append(item)
    return found


def _workspace_models(db: sqlite3.Connection) -> Optional[List[str]]:
    """Every model class the pass knew a cascade for, or None for an index written before the pass kept the list."""
    try:
        found = db.execute("SELECT value FROM meta WHERE key = ?", (MODELS_META,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return json.loads(found[0]) if found else None


def unread_lists(db: sqlite3.Connection, function: str) -> List[dict]:
    """The admin lists a pass could not read for the admin class `function` is, or is a method of: `admin`, `attribute` and
    `why`, so `calls` can say the methods those lists name have no row."""
    try:
        found = db.execute("SELECT value FROM meta WHERE key = ?", (UNREAD_META,)).fetchone()
    except sqlite3.OperationalError:
        return []
    owner = function.rpartition(".")[0]
    return [{"admin": item["symbol"], "attribute": item["what"], "why": item["why"]}
            for item in (json.loads(found[0]) if found else []) if item.get("pass") == "admin" and item["symbol"] in (function, owner)]


def signal_links(db: sqlite3.Connection) -> Tuple[List[Tuple[dict, dict]], List[Tuple[dict, dict]]]:
    """(kept, dropped) pairs of (`signal_send` row, `signal_receiver` row) for the same signal. A pair is dropped when both
    rows name a sender the text settles and the two differ (signalsenders.py); every other pair is kept."""
    receivers: Dict[str, List[dict]] = {}
    for entry in _select(db, "kind = 'signal_receiver'", ()):
        receivers.setdefault(entry["pattern"], []).append(entry)
    models = _workspace_models(db)
    kept, dropped = [], []
    for send in _select(db, "kind = 'signal_send'", ()):
        senders = send["may_run"].get("senders") if isinstance(send["may_run"], dict) else None
        for receiver in receivers.get(send["pattern"], ()):
            matches = signalsenders.compatible(receiver["route_name"], send["route_name"], senders, models)
            (kept if matches else dropped).append((send, receiver))
    return kept, dropped


def signal_callees(db: sqlite3.Connection, function: str) -> List[dict]:
    """The receivers of the signals `function` sends: `receiver`, `signal`, the `sender` the registration names and the
    `send_sender` the call passes (each None when the text does not settle it), `via` (how the send is made), where the
    send is (`file`, `line`) and where the receiver is registered (`registered_at`), always `likely`."""
    return [{"receiver": receiver["target"], "signal": send["pattern"], "sender": receiver["route_name"],
             "send_sender": send["route_name"], "via": send["declared_by"], "file": send["file"], "line": send["line"],
             "registered_at": f"{receiver['file']}:{receiver['line']}", "certainty": "likely",
             "why": "the call sends the signal, and Django runs each receiver connected to it for the sender"}
            for send, receiver in signal_links(db)[0] if send["target"] == function]


def targets(db: sqlite3.Connection) -> Dict[str, str]:
    """{function: file:line:col} of each function Django runs on its own, for a walk that takes such a function as run."""
    kinds = ",".join("?" * len(RUN_BY_DJANGO))
    return {entry["target"]: f"{entry['file']}:{entry['line']}:0"
            for entry in _select(db, f"kind IN ({kinds})", RUN_BY_DJANGO)}


def send_edges(db: sqlite3.Connection) -> List[tuple]:
    """(sender function, receiver, file:line:0 of the send) for each receiver of a signal a function sends."""
    return [(send["target"], receiver["target"], f"{send['file']}:{send['line']}:0") for send, receiver in signal_links(db)[0]]
