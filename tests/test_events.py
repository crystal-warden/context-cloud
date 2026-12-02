"""The edit event log (A8): the scripted session's timeline against its hand written facts, the diff summary, sessions,
retention, "what changed since revision N", and the proxy worker's own events."""
import json
import sqlite3
from pathlib import Path

import pytest

from contextcloud.events import EventLog, changed_since, diff, edge_signature, timeline
from contextcloud.indexer import Indexer
from contextcloud.store import Store


def call(subject, name, target, resolution="semantic"):
    return edge_signature({"kind": "calls", "subject": subject, "name": name, "target": target, "resolution": resolution})


def test_a_rename_carries_what_the_symbol_holds_and_the_edges_through_it():
    before = ([["m.f", "function", 1], ["m.f.x", "parameter", 1], ["m.g", "function", 5]],
              [call("m.g", "f", "m.f"), call("m.f", "len", "builtins.len")])
    after = ([["m.h", "function", 1], ["m.h.x", "parameter", 1], ["m.g", "function", 5]],
             [call("m.g", "h", "m.h"), call("m.h", "len", "builtins.len")])
    d = diff(before, after)
    assert d["renamed"] == [["m.f", "m.h"]] and d["added"] == [] and d["removed"] == []
    # the call inside the renamed function is the same call; the caller's call is spelled anew, so it changed
    assert d["touched"] == ["m.g"] and len(d["edges_added"]) == len(d["edges_removed"]) == 1


def test_an_added_symbol_is_listed_without_its_parameters_and_two_new_names_are_not_a_rename():
    before = ([["m.f", "function", 1]], [])
    after = ([["m.f", "function", 1], ["m.a", "function", 4], ["m.a.p", "parameter", 4], ["m.b", "function", 8]], [])
    assert diff(before, after)["added"] == ["m.a", "m.b"]
    # two gone and two new in one scope on other lines: not paired by guess
    two = diff(([["m.a", "function", 1], ["m.b", "function", 3]], []), ([["m.c", "function", 2], ["m.d", "function", 4]], []))
    assert two["renamed"] == [] and two["added"] == ["m.c", "m.d"] and two["removed"] == ["m.a", "m.b"]


def test_an_edge_that_only_moved_a_line_is_not_a_change():
    edges = [call("m.g", "f", "m.f")]
    assert diff(([["m.g", "function", 1]], edges), ([["m.g", "function", 9]], edges)) == {
        "added": [], "removed": [], "renamed": [], "touched": [], "edges_added": [], "edges_removed": []}


def small_repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("def f(x):\n    return x\n")
    store = Store(tmp_path / "index.sqlite")
    now = [1_000_000.0]
    store.events.clock = lambda: now[0]
    indexer = Indexer(root, store)
    indexer.index_all()
    return root, store, indexer, now


def test_the_syntax_stage_carries_no_diff_and_prunes_nothing(tmp_path, monkeypatch):
    root, store, indexer, now = small_repo(tmp_path)
    monkeypatch.setattr(EventLog, "prune", lambda self, now=None: pytest.fail("pruned in the syntax stage"))
    indexer.set_working_syntax("a.py", "def f(x):\n    return x\n\n\ndef g():\n    return f(1)\n", version=2, serial=1)
    row = store.db.execute("SELECT kind, version, serial, added, edges_added, size, sha256 FROM events "
                           "ORDER BY event DESC LIMIT 1").fetchone()
    assert row[:5] == ("syntax", 2, 1, None, None) and row[5] > 0 and len(row[6]) == 64


def test_sessions_follow_open_and_close_and_a_configurable_gap(tmp_path):
    root, store, indexer, now = small_repo(tmp_path)
    store.events.gap = 60
    text = (root / "a.py").read_text()
    indexer.opened("a.py", text)            # within the gap of the full index: the same session
    now[0] += 30
    indexer.closed("a.py")                  # the last open document: the session ends
    now[0] += 1
    indexer.opened("a.py", text)            # a new session at once
    now[0] += 61
    indexer.set_working("a.py", text + "\n\ndef g():\n    return 2\n")   # past the gap: another, a.py still open
    now[0] += 1
    indexer.closed("a.py")
    rows = store.db.execute("SELECT session, ended_by, open FROM sessions ORDER BY session").fetchall()
    assert rows == [(1, "close", "[]"), (2, "idle", '["a.py"]'), (3, "close", "[]")]
    kinds = [r for r in store.db.execute("SELECT session, kind FROM events ORDER BY event")]
    assert kinds[-3:] == [(2, "opened"), (3, "resolved"), (3, "closed")]


def test_the_log_is_bounded_by_count_and_by_age(tmp_path):
    root, store, indexer, now = small_repo(tmp_path)
    log = store.events
    log.max_events, log.max_age_days = 10, 1
    text = (root / "a.py").read_text()
    for i in range(30):
        now[0] += 1
        indexer.set_working_syntax("a.py", text + f"\n# {i}\n")
    assert log.prune() > 0 and store.db.execute("SELECT count(*) FROM events").fetchone()[0] == 10
    now[0] += 2 * 86400
    indexer.set_working_syntax("a.py", text)
    log.prune()
    assert store.db.execute("SELECT count(*) FROM events").fetchone()[0] == 1
    # the state a diff is computed against is not history: it stays, so the next resolution still has its baseline
    assert store.db.execute("SELECT count(*) FROM event_state WHERE file = 'a.py' AND tier = 'saved'").fetchone()[0] == 1
    assert changed_since(store.db, 0)["complete"] is False


def test_a_save_prunes_the_log(tmp_path):
    root, store, indexer, now = small_repo(tmp_path)
    store.events.max_events = 3
    for i in range(5):
        indexer.set_working_syntax("a.py", f"x = {i}\n")
    (root / "a.py").write_text("def f(x):\n    return x + 1\n")
    indexer.sync_saved(["a.py"])
    assert store.db.execute("SELECT count(*) FROM events").fetchone()[0] == 3


def test_what_changed_since_a_revision_is_one_query_with_net_changes(tmp_path):
    root, store, indexer, now = small_repo(tmp_path)
    start = store.db.execute("SELECT max(revision) FROM revisions").fetchone()[0]
    (root / "a.py").write_text("def f(x):\n    return x\n\n\ndef tmp():\n    pass\n")
    indexer.sync_saved(["a.py"])                         # tmp added
    (root / "a.py").write_text("def f(x):\n    return x\n\n\ndef g():\n    return f(1)\n")
    indexer.sync_saved(["a.py"])                         # tmp renamed to g (same line), g calls f
    (root / "b.py").write_text("from a import g\n\n\ndef h():\n    return g()\n")
    indexer.sync_saved(["b.py"])
    calls = []
    store.db.set_trace_callback(lambda sql: calls.append(sql) if sql.lstrip().upper().startswith(("WITH", "SELECT")) else None)
    answer = changed_since(store.db, start, tier="saved")
    store.db.set_trace_callback(None)
    assert len(calls) == 1 and answer["complete"]
    by_file = {f["file"]: f for f in answer["files"]}
    assert by_file["a.py"]["symbols"] == [{"symbol": "a.g", "action": "added"}]   # tmp came and went as g
    assert by_file["b.py"]["symbols"] == [{"symbol": "b.h", "action": "added"}]
    assert by_file["b.py"]["edges_added"] > 0
    middle = store.db.execute("SELECT revision FROM events WHERE kind = 'saved' AND file = 'a.py' ORDER BY event"
                              ).fetchall()[0][0]
    later = {f["file"]: f for f in changed_since(store.db, middle)["files"]}
    assert later["a.py"]["symbols"] == [{"symbol": "a.g", "action": "renamed", "from": "a.tmp"}]


def test_the_worker_logs_a_dropped_resolution_and_a_refusal_without_its_path(tmp_path, monkeypatch):
    from contextcloud.lsp_proxy import Worker
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.py").write_text("def f():\n    return 1\n")
    (tmp_path / "secret_place").mkdir()
    worker = Worker(root, tmp_path / "index.sqlite", debounce=60)
    try:
        open_msg = {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {
            "uri": f"file://{root}/a.py", "version": 1, "text": "def f():\n    return 1\n\n\ndef g():\n    return f()\n"}}}
        worker.handle(json.dumps(open_msg).encode())
        outside = {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {
            "uri": f"file://{tmp_path}/secret_place/x.py", "version": 1, "text": "x = 1\n"}}}
        worker.handle(json.dumps(outside).encode())
        real = worker.slow.facts_and_reaches

        def newer_text_arrives(*args, **kwargs):
            facts = real(*args, **kwargs)
            worker.docs["a.py"].serial += 1
            return facts

        monkeypatch.setattr(worker.slow, "facts_and_reaches", newer_text_arrives)
        worker._resolve("a.py")
        monkeypatch.setattr(worker.slow, "facts_and_reaches", real)
    finally:
        worker.stop()           # what is pending is resolved first: the newer text, written this time
    db = sqlite3.connect(tmp_path / "index.sqlite")
    rows = db.execute("SELECT kind, file, serial, added FROM events WHERE kind IN "
                      "('opened', 'syntax', 'dropped', 'resolved', 'refused') ORDER BY event").fetchall()
    assert [r[0] for r in rows] == ["opened", "syntax", "refused", "dropped", "resolved"]
    assert rows[2][1] == "" and rows[3][2] == 0 and rows[3][3] is None
    assert json.loads(rows[4][3]) == ["a.g"]           # the diff at the resolved stage, against the saved file
    everything = json.dumps(db.execute("SELECT * FROM events").fetchall()) + json.dumps(
        db.execute("SELECT * FROM sessions").fetchall())
    assert "secret_place" not in everything


# -- certainty changes: certification moves an edge whose own line did not change
PATCH = "import a\n\n\ndef other(x):\n    return 0\n\n\nsetattr(a, \"f\", other)\n"


def caller_repo(tmp_path):
    """a.f, called from b.g; the index made, and the clock the tests move."""
    root, store, indexer, now = small_repo(tmp_path)
    (root / "b.py").write_text("from a import f\n\n\ndef g():\n    return f(1)\n")
    indexer.sync_saved(["b.py"])
    return root, store, indexer, now


def moved(store, kind=None):
    sql = "SELECT event, kind, file, tier, cause, certainty_changed FROM events WHERE certainty_changed IS NOT NULL"
    rows = store.db.execute(sql + (" AND kind = ?" if kind else "") + " ORDER BY event", (kind,) if kind else ()).fetchall()
    return [(e, k, f, t, c, json.loads(ch)) for e, k, f, t, c, ch in rows]


def test_a_patch_saved_in_one_file_moves_a_call_in_another_and_names_the_save_as_its_cause(tmp_path):
    root, store, indexer, now = caller_repo(tmp_path)
    start = store.db.execute("SELECT max(revision) FROM revisions").fetchone()[0]
    churn = timeline(store.db)["sessions"][-1]["churn"]
    (root / "c.py").write_text(PATCH)
    indexer.sync_saved(["c.py"])
    rows = moved(store)
    save = store.db.execute("SELECT event FROM events WHERE kind = 'saved' AND file = 'c.py'").fetchone()[0]
    assert [(k, f, t, c) for _, k, f, t, c, _ in rows] == [("recertified", "b.py", "saved", save)]
    change = rows[0][5][0]
    assert (change["subject"], change["target"], change["from"], change["to"]) == ("b.g", "a.f", "semantic", "unknown")
    assert change["reason"] == "patched: raw a.f; assigned at c.py:8"
    # "what changed since N" finds it, in b.py, though b.py was not written; still one query
    calls = []
    store.db.set_trace_callback(lambda sql: calls.append(sql) if sql.lstrip().upper().startswith(("WITH", "SELECT")) else None)
    answer = changed_since(store.db, start, tier="saved")
    store.db.set_trace_callback(None)
    by_file = {f["file"]: f for f in answer["files"]}
    assert len(calls) == 1
    assert by_file["b.py"]["certainty"] == {"less_certain": 1, "more_certain": 0, "reason_only": 0}
    assert by_file["b.py"]["symbols"] == [] and by_file["c.py"]["certainty"]["less_certain"] == 0
    # the timeline says it in plain words, and it is not the person's change to b.py
    session = timeline(store.db)["sessions"][-1]
    assert session["churn"] == dict(churn, **{"c.py": 1})
    assert session["certainty"] == {"less_certain": 1, "more_certain": 0, "reason_only": 0}
    words = [e["words"] for e in session["events"] if e["kind"] == "recertified"]
    assert words == ["b.py on disk, after a change in c.py: b.g's call to a.f went from certain to can't tell: "
                     "f is patched at c.py:8"]
    assert session["certainty_words"] == "Certainty changes: 1 call became less certain."
    # the patch removed: certain again, and saving b.py itself afterwards reports nothing more
    (root / "c.py").write_text(PATCH.replace('setattr(a, "f", other)\n', ""))
    indexer.sync_saved(["c.py"])
    (root / "b.py").write_text((root / "b.py").read_text() + "\n\ndef h():\n    return 2\n")
    indexer.sync_saved(["b.py"])
    rows = moved(store)
    assert [(c["from"], c["to"]) for *_, changes in rows for c in changes] == [("semantic", "unknown"),
                                                                               ("unknown", "semantic")]
    assert "and no longer is" in timeline(store.db)["sessions"][-1]["certainty_changed"][-1]["words"]


def test_a_change_in_the_files_own_buffer_is_on_its_own_event(tmp_path):
    root, store, indexer, now = caller_repo(tmp_path)
    text = (root / "b.py").read_text() + "\n\nimport a\na.f = lambda x: 0\n"
    indexer.set_working("b.py", text)
    rows = moved(store)
    assert [(k, f, t, c) for _, k, f, t, c, _ in rows] == [("resolved", "b.py", "working", None)]
    assert rows[0][5][0]["reason"].startswith("patched: raw a.f; assigned at b.py:")


def test_a_closed_buffer_takes_its_patch_with_it(tmp_path):
    root, store, indexer, now = caller_repo(tmp_path)
    indexer.set_working("b.py", (root / "b.py").read_text() + "\n\ndef h():\n    return 2\n")
    indexer.set_working("c.py", PATCH)                                     # never saved
    indexer.closed("c.py")
    rows = moved(store, "recertified")
    close = store.db.execute("SELECT event FROM events WHERE kind = 'closed'").fetchone()[0]
    assert [(f, t, changes[0]["from"], changes[0]["to"]) for _, _, f, t, _, changes in rows] == [
        ("b.py", "working", "semantic", "unknown"), ("b.py", "working", "unknown", "semantic")]
    assert rows[-1][4] == close


def test_the_syntax_stage_does_no_certainty_work_and_a_pending_buffer_waits_for_its_resolution(tmp_path, monkeypatch):
    root, store, indexer, now = caller_repo(tmp_path)
    b = (root / "b.py").read_text()
    indexer.set_working("b.py", b + "\n\ndef h():\n    return 2\n")
    calls = []
    real = EventLog.recertified
    monkeypatch.setattr(EventLog, "recertified", lambda self, *a, **k: calls.append(a) or real(self, *a, **k))
    indexer.set_working_syntax("b.py", b + "\n\ndef h():\n    return 3\n")
    assert calls == []
    indexer.set_working("c.py", PATCH)            # b.py's buffer is pending: its edges are syntax, not compared
    assert moved(store) == []
    indexer.set_working("b.py", b + "\n\ndef h():\n    return 3\n")
    rows = moved(store)
    assert [(k, f) for _, k, f, *_ in rows] == [("resolved", "b.py")] and rows[0][5][0]["to"] == "unknown"


def test_a_rename_carries_the_certainty_of_the_edges_through_it(tmp_path):
    root, store, indexer, now = caller_repo(tmp_path)
    (root / "c.py").write_text(PATCH)
    indexer.sync_saved(["c.py"])
    before = len(moved(store))
    (root / "b.py").write_text("from a import f\n\n\ndef g2():\n    return f(1)\n")     # g renamed, same line
    indexer.sync_saved(["b.py"])
    assert len(moved(store)) == before
    row = store.db.execute("SELECT renamed FROM events WHERE kind = 'saved' ORDER BY event DESC LIMIT 1").fetchone()
    assert json.loads(row[0]) == [["b.g", "b.g2"]]


def test_an_index_made_before_certainty_was_logged_gains_its_columns_and_starts_silently(tmp_path):
    db = sqlite3.connect(tmp_path / "old.sqlite")
    db.execute("CREATE TABLE events (event INTEGER PRIMARY KEY, session INTEGER, kind TEXT NOT NULL, file TEXT NOT NULL"
               " DEFAULT '', tier TEXT, revision INTEGER, version INTEGER, serial INTEGER, at REAL NOT NULL, clock REAL"
               " NOT NULL, sha256 TEXT, size INTEGER, error_nodes INTEGER, added TEXT, removed TEXT, renamed TEXT, touched"
               " TEXT, edges_added INTEGER, edges_removed INTEGER, edges TEXT, detail TEXT)")
    db.execute("CREATE TABLE event_state (file TEXT NOT NULL, tier TEXT NOT NULL, event INTEGER, symbols TEXT NOT NULL,"
               " edges TEXT NOT NULL, PRIMARY KEY (file, tier))")
    db.commit()
    db.close()
    store = Store(tmp_path / "old.sqlite")
    for table, column in (("events", "certainty_changed"), ("events", "cause"), ("event_state", "certainty")):
        assert column in {row[1] for row in store.db.execute(f"PRAGMA table_info({table})")}


def test_certainty_words_use_the_apps_words():
    from contextcloud.events import certainty_change, certainty_words
    signature = call("app.fetch", "json", "requests.Response.json")
    note = ("declared: raw requests.Response.json; the receiver is what app.get returns, declared as Optional[Response],"
            " so which class it is depends on the run")
    down = certainty_change(signature, ("semantic", None), ("heuristic", note))
    assert down["direction"] == "less_certain" and certainty_words(down) == (
        "app.fetch's call to requests.Response.json went from certain to likely: the receiver is what app.get returns, "
        "declared as Optional[Response], so which class it is depends on the run")
    unknown = certainty_change(signature, ("heuristic", note), ("unknown", "stale: read against requests 2.31; the "
                                                                "environment no longer has requests"))
    assert certainty_words(unknown, "pyproject.toml").startswith("app.fetch's call to requests.Response.json went from "
                                                                 "likely to can't tell: read against requests 2.31")
    assert certainty_words(unknown, "pyproject.toml").endswith("(after a change in pyproject.toml)")
