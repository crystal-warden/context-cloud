"""The model audit of contested calls (contextcloud/model_audit.py), with recorded model answers: no model runs here.

`tests/model_audit_case/repo` holds five calls where scip-python 0.6.8 genuinely disagreed with Context Cloud before the
`returned` certification rule landed (its real index of the tree is `contested.scip`), `truth.json` what each reaches
when the code runs (checked below by running it), and `answers.json` recorded answers from a live run
plus hand-written test inputs under `"constructed"`. The `returned`
rule makes the three calls where Context Cloud was wrong (`deco.py:9`, `deco_hop.py:26`, `deco_hop2.py:26`) `unknown`, so
only `deco_ok.py:15` and `deco_reg.py:30` remain contested; Context Cloud is right at both. The replay client answers
each prompt with the recorded answer for its call site, or an override.
"""
import http.server
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from contextcloud import journeyman
from contextcloud import model_audit as M
from contextcloud import model_client as C
from contextcloud.analytics import Analytics
from contextcloud.audit import as_text, audit
from contextcloud.cli import main
from contextcloud.context import ContextBuilder
from contextcloud.edge_evidence import contest_lines, contests
from contextcloud.events import timeline
from contextcloud.store import Store

CASE = Path(__file__).resolve().parent / "model_audit_case"
RECORDED = json.loads((CASE / "answers.json").read_text())
CONSTRUCTED = RECORDED["constructed"]
TRUTH = {t["trace"]: t for t in json.loads((CASE / "truth.json").read_text())["sites"]}
CONTESTED_SITES = ("deco_ok.py:15", "deco_reg.py:30")
RETURNED_SITES = ("deco.py:9", "deco_hop.py:26", "deco_hop2.py:26")


def site_of(messages):
    return messages[1]["content"].split("\n", 3)[2].split(",", 1)[0]


class Replay:
    """A client with the recorded answers; `answers` overrides some, `fail` raises Unavailable from that call on."""

    def __init__(self, answers=None, fail=None, model="gemma4"):
        self.model, self.engine, self.url = model, M.engine_name(model), "http://127.0.0.1:1/v1/chat/completions"
        self.answers = {k: v["answer"] for k, v in RECORDED["answers"].items()}
        self.answers.update(answers or {})
        self.fail, self.asked, self.prompts = fail, [], []

    def ask(self, messages, max_tokens=M.MAX_TOKENS):
        if self.fail is not None and len(self.asked) >= self.fail:
            self.asked.append(site_of(messages))
            raise M.Unavailable("the model endpoint at http://127.0.0.1:1 could not be reached: refused")
        self.asked.append(site_of(messages))
        self.prompts.append(messages)
        return self.answers[site_of(messages)], {"completion_tokens": 1}


def recorded_scip(tree, out):
    shutil.copyfile(CASE / "contested.scip", out)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(CASE / "repo", root)
    (root / ".journeyman").mkdir()
    return root


def run(repo, client, **kw):
    return audit(repo, repo / journeyman.INDEX, runner=recorded_scip, version="0.6.8", model=client, **kw)


def by_site(report):
    return {c["trace"]: c for c in report["contested"]}


def assert_returned_sites_uncontested(repo, report=None):
    """The three wrong decorator sites are now unknown with the `returned` reason and never contested."""
    if report is not None:
        got = by_site(report)
        assert sorted(got) == list(CONTESTED_SITES)
        assert set(RETURNED_SITES).isdisjoint(got)
    db = sqlite3.connect(repo / journeyman.INDEX)
    try:
        rows = {(f, l): (r, t, n) for f, l, r, t, n in db.execute(
            "SELECT file, line, resolution, target, note FROM edges WHERE tier = 'saved' AND kind = 'calls'")}
        for trace in RETURNED_SITES:
            f, l = trace.split(":")
            res, target, note = rows[(f, int(l))]
            assert res == "unknown" and target is None and note and note.startswith("returned:"), (trace, res, target, note)
    finally:
        db.close()


def test_the_truth_is_what_the_code_runs(repo):
    """truth.json is checked by running each module: the object its name holds is the function truth names."""
    for t in TRUTH.values():
        code = (f"import inspect, {t['module']} as m; f = getattr(m, {t['name']!r}); "
                "lines, first = inspect.getsourcelines(f); "
                "print(f.__module__ + '.' + f.__name__, first + [l.lstrip().startswith('def ') for l in lines].index(True))")
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=CASE / "repo", capture_output=True, text=True,
                              check=True)
        assert done.stdout.split() == [t["target"], str(t["line"])], t["trace"]
    report = audit(repo, repo / journeyman.INDEX, runner=recorded_scip, version="0.6.8")
    assert_returned_sites_uncontested(repo, report)


def test_verdicts_from_recorded_answers_sit_beside_the_contests(repo):
    client = Replay()
    report = run(repo, client)
    # the contests and the exit status are what the scip-python audit alone gives; the three wrong sites are unknown
    assert report["exit"] == 3 and sorted(by_site(report)) == list(CONTESTED_SITES)
    assert_returned_sites_uncontested(repo, report)
    model = report["model_audit"]
    assert model["status"] == "done" and model["asked"] == 2 and model["engine"] == "model:gemma4"
    assert model["prompt_version"] == M.PROMPT_VERSION and len(model["seconds"]["per_site"]) == 2
    assert sorted(client.asked) == list(CONTESTED_SITES)                 # one request a site, no retry
    got = {c["trace"]: c["model"] for c in report["contested"]}
    assert all(len(v) == 1 and v[0]["proof"] is False for v in got.values())
    for site in CONTESTED_SITES:
        assert got[site][0]["verdict"] == "context_cloud"
        assert got[site][0]["trace"] and all(q["verified"] for q in got[site][0]["quoted"])
    # Context Cloud's own answer is untouched: the contested calls are still semantic, to their targets
    db = sqlite3.connect(repo / journeyman.INDEX)
    rows = dict(((f, l), (r, t)) for f, l, r, t in db.execute(
        "SELECT file, line, resolution, target FROM edges WHERE tier = 'saved' AND kind = 'calls'"))
    assert rows[("deco_ok.py", 15)] == ("semantic", "deco_ok.audit_log")
    assert rows[("deco_reg.py", 30)] == ("semantic", "deco_reg.fallback")
    # a verdict is never an engine's answer: edge_evidence holds only scip-python's
    assert {e for (e,) in db.execute("SELECT DISTINCT engine FROM edge_evidence")} == {"scip-python"}
    stored = db.execute("SELECT model, prompt_version, verdict, sha256, inputs, answer FROM model_evidence WHERE file = "
                        "'deco_ok.py'").fetchone()
    assert stored[:3] == ("gemma4", M.PROMPT_VERSION, "context_cloud") and json.loads(stored[4])["deco_ok.py"] == stored[3]
    assert stored[5] == RECORDED["answers"]["deco_ok.py:15"]["answer"]
    db.close()
    # constructed answers (hand-written test inputs, not model output) exercise `other` and `neither` on the surviving sites
    constructed = Replay(answers={"deco_ok.py:15": CONSTRUCTED["deco_ok.py:15"]["other"],
                                  "deco_reg.py:30": CONSTRUCTED["deco_reg.py:30"]["neither"]})
    report2 = run(repo, constructed, model_again=True)
    got2 = {c["trace"]: c["model"] for c in report2["contested"]}
    [ok] = got2["deco_ok.py:15"]
    assert (ok["verdict"], ok["agrees_with"], ok["target"]) == ("other", ["scip-python"], "deco_ok.charge")
    assert ok["relation"] == "agrees with scip-python" and ok["target_line"] == 10
    assert ok["trace"] and all(q["verified"] for q in ok["quoted"])
    [reg] = got2["deco_reg.py:30"]
    assert (reg["verdict"], reg["target"], reg["target_line"]) == ("neither", "deco_reg.ship", 18)


def test_the_prompt_has_the_site_the_definitions_and_the_bindings_checked(repo):
    client = Replay()
    report = run(repo, client)
    assert_returned_sites_uncontested(repo, report)
    [messages] = [m for m in client.prompts if site_of(m) == "deco_reg.py:30"]
    user = messages[1]["content"]
    assert "deco_reg.py, the whole file" in user and "   14|     return fallback" in user
    assert "Context Cloud: `deco_reg.fallback`, certain" in user and "- rebound: no;" in user and "- returned: no;" in user and "- Jedi resolved" in user
    assert "scip-python (scip-python 0.6.8): `deco_reg.hold`." in user
    assert "### `deco_reg.fallback` (named by Context Cloud), deco_reg.py:9-10" in user
    assert "### `deco_reg.hold` (named by scip-python), deco_reg.py:22-25" in user and "   22| @swap" in user
    assert '"quoted"' in user and '"target"' in user and "cannot tell" in user


def test_text_pack_mcp_and_code_map_show_the_verdict_as_a_reading(repo):
    client = Replay(answers={"deco_ok.py:15": CONSTRUCTED["deco_ok.py:15"]["other"],
                             "deco_reg.py:30": CONSTRUCTED["deco_reg.py:30"]["neither"]})
    report = run(repo, client)
    assert_returned_sites_uncontested(repo, report)
    text = as_text(report)
    assert "Model audit (model:gemma4, prompt model-audit/1; a model's reading, never proof" in text
    assert "A model's reading, not proof (gemma4, prompt model-audit/1): it agrees with scip-python, deco_ok.charge" \
           in text
    assert "Exit status 3" in text and "the model audit" in text
    lines = contest_lines(by_site(report)["deco_reg.py:30"])
    assert any("it names neither answer but deco_reg.ship at deco_reg.py:18" in line for line in lines)
    assert any(line.strip().startswith("Its trace:") for line in lines)
    # the MCP `where` and `contested` (both read contests), and the context pack
    index = repo / journeyman.INDEX
    analytics = Analytics(index, repo)
    try:
        [c] = analytics.where("deco_ok.audit_log")["contested"]
        assert c["model"][0]["verdict"] == "other"
    finally:
        analytics.close()
    builder = ContextBuilder(index, repo)
    try:
        pack = builder.pack("deco_ok.checkout").render()
        assert "[semantic, contested]" in pack and "A model's reading, not proof (gemma4" in pack
        assert "it agrees with scip-python, deco_ok.charge at deco_ok.py:10" in pack
    finally:
        builder.close()
    answer = journeyman.where(repo, "deco_ok.checkout")
    [site] = [s for s in answer["calls"] if s.get("contested")]
    [reading] = site["contested"]["modelReadings"]
    assert reading["verdict"] == "other" and reading["proof"] is False and reading["model"] == "gemma4"
    assert "A model's reading" in site["contested"]["note"]


def test_the_edit_log_records_each_verdict_in_plain_words(repo):
    client = Replay(answers={"deco_ok.py:15": CONSTRUCTED["deco_ok.py:15"]["other"]})
    report = run(repo, client)
    assert_returned_sites_uncontested(repo, report)
    db = sqlite3.connect(repo / journeyman.INDEX)
    try:
        rows = db.execute("SELECT file, tier, detail FROM events WHERE kind = 'model_verdict' ORDER BY file").fetchall()
        said = timeline(db)
    finally:
        db.close()
    assert [r[0] for r in rows] == sorted(t.split(":")[0] for t in CONTESTED_SITES) and {r[1] for r in rows} == {"saved"}
    ok = [r[2] for r in rows if r[0] == "deco_ok.py"][0]
    assert ok == ("deco_ok.checkout's call to deco_ok.audit_log at deco_ok.py:15 is contested; a model (gemma4, prompt "
                  "model-audit/1) traced it and agrees with scip-python (deco_ok.charge). A model's reading, not "
                  "proof: Context Cloud's answer stays its verdict.")
    reg = [r[2] for r in rows if r[0] == "deco_reg.py"][0]
    assert reg == ("deco_reg.route's call to deco_reg.fallback at deco_reg.py:30 is contested; a model (gemma4, prompt "
                   "model-audit/1) traced it and agrees with Context Cloud. A model's reading, not proof: Context "
                   "Cloud's answer stays its verdict.")
    words = [e["words"] for s in said["sessions"] for e in s["events"] if e["kind"] == "model_verdict"]
    assert ok in words and reg in words and len(words) == 2
    # a verdict is not a change by the person, nor a certainty change
    verdict_events = [e for s in said["sessions"] for e in s["events"] if e["kind"] == "model_verdict"]
    assert all(not e["change"] and not e["certainty_changed"] for e in verdict_events)


def test_a_malformed_answer_is_cannot_tell_and_never_retried(repo):
    client = Replay(answers={"deco_ok.py:15": "I think it calls audit_log, probably.",
                             "deco_reg.py:30": '{"trace": "x", "target": 7}'})
    report = run(repo, client)
    assert_returned_sites_uncontested(repo, report)
    got = by_site(report)
    for site in CONTESTED_SITES:
        [v] = got[site]["model"]
        assert v["verdict"] == "cannot_tell" and v["why"] == "the answer was not the JSON object asked for"
    assert sorted(client.asked) == list(CONTESTED_SITES)                 # each asked once


@pytest.mark.parametrize("answer, why", [
    ('{"trace": [], "target": "cannot tell", "definition": null, "quoted": []}', "the model said it cannot tell"),
    ('{"trace": [], "target": "deco_ok.nowhere", "quoted": [{"file": "deco_ok.py", "line": 6, "text": "    return '
     'audit_log"}]}', "it named deco_ok.nowhere, which the index does not hold"),
    ('{"trace": [], "target": "deco_ok.audit_log", "quoted": [{"file": "deco_ok.py", "line": 6, "text": "return '
     'something_else"}]}', "none of the lines it quoted is in the code"),
    ('{"trace": [], "target": "deco_ok.audit_log", "quoted": []}', "it quoted no line of the code"),
])
def test_cannot_tell_cases(repo, answer, why):
    report = run(repo, Replay(answers={"deco_ok.py:15": answer}))
    assert_returned_sites_uncontested(repo, report)
    [v] = by_site(report)["deco_ok.py:15"]["model"]
    assert v["verdict"] == "cannot_tell" and v["why"] == why and v["target"] is None


def test_a_quote_with_the_wrong_number_or_the_line_prefix_is_found(repo):
    answer = ('```json\n{"trace": ["a"], "target": "audit_log", "definition": "deco_ok.py:1", "quoted": [{"file": '
              '"deco_ok.py", "line": 40, "text": "    6| return audit_log"}]}\n```')
    report = run(repo, Replay(answers={"deco_ok.py:15": answer}))
    assert_returned_sites_uncontested(repo, report)
    [v] = by_site(report)["deco_ok.py:15"]["model"]
    assert v["verdict"] == "context_cloud" and v["target"] == "deco_ok.audit_log"     # a bare name matches the candidate
    assert v["quoted"] == [{"file": "deco_ok.py", "line": 40, "text": "return audit_log", "verified": True,
                            "found_at": 6}]


def test_an_unreachable_endpoint_records_nothing_and_stops(repo):
    client = Replay(fail=1)
    report = run(repo, client)
    assert_returned_sites_uncontested(repo, report)
    model = report["model_audit"]
    assert model["status"] == "unavailable" and "could not be reached" in model["reason"]
    assert model["asked"] == 1 and len(client.asked) == 2                # the second failed, the rest were not asked
    assert report["exit"] == 3                                           # the audit's own answer is unchanged
    assert sum(1 for c in report["contested"] if c["model"]) == 1
    assert "stopped:" in as_text(report)
    db = sqlite3.connect(repo / journeyman.INDEX)
    assert db.execute("SELECT count(*) FROM model_evidence").fetchone()[0] == 1
    db.close()


def test_a_fresh_verdict_is_not_asked_again_and_stale_ones_are_not_shown(repo):
    first = run(repo, Replay())
    assert_returned_sites_uncontested(repo, first)
    again = Replay()
    report = run(repo, again)
    assert again.asked == [] and report["model_audit"]["earlier"] == 2
    assert all(c["model"] for c in report["contested"])
    forced = Replay()
    run(repo, forced, model_again=True)
    assert sorted(forced.asked) == list(CONTESTED_SITES)
    # a changed call file: its verdict is about other text, so it is not shown and the next pass removes it
    path = repo / "deco_ok.py"
    path.write_text(path.read_text() + "\n\ndef extra():\n    return 0\n")
    later = Replay()
    report = run(repo, later)
    assert later.asked == ["deco_ok.py:15"] and report["model_audit"]["removed_stale"] == 1
    # the other engine's answers gone: no contest is left, whatever the verdicts said (a verdict makes no contest)
    store = Store(repo / journeyman.INDEX)
    try:
        with store.db:
            store.db.execute("DELETE FROM edge_evidence")
        assert contests(store.db, "saved") == []
        assert store.db.execute("SELECT count(*) FROM model_evidence").fetchone()[0] == 2
    finally:
        store.close()


def test_a_verdict_about_another_contest_or_another_definition_text_is_not_shown(repo):
    report = run(repo, Replay())
    assert_returned_sites_uncontested(repo, report)
    index = repo / journeyman.INDEX
    store = Store(index)
    try:
        [c] = [c for c in contests(store.db, "saved") if c["trace"] == "deco_ok.py:15"]
        assert c["model"]
        # another contest at the same site: the other engine names something else now
        changed = json.loads(json.dumps(c))
        changed["engines"][0]["target"] = "deco_ok.replace_with_log"
        assert M.verdicts(store.db, changed) == []
        # a file the model was shown has other text in the index now
        with store.db:
            store.db.execute("UPDATE model_evidence SET inputs = json_set(inputs, '$.\"deco_ok.py\"', 'x') "
                             "WHERE file = 'deco_ok.py'")
        assert M.verdicts(store.db, c) == []
    finally:
        store.close()


def test_off_by_default_and_configured_by_the_environment(monkeypatch, repo, capsys):
    for name in (M.ENV_ENDPOINT, M.ENV_MODEL, M.ENV_KEY):
        monkeypatch.delenv(name, raising=False)
    assert C.configured() is None
    monkeypatch.setenv(M.ENV_ENDPOINT, "http://127.0.0.1:8888/v1")
    assert C.configured() is None                                        # a model name is needed too
    monkeypatch.setenv(M.ENV_MODEL, "gemma4")
    client = C.configured()
    assert client.url == "http://127.0.0.1:8888/v1/chat/completions" and client.engine == "model:gemma4"
    monkeypatch.setenv(M.ENV_ENDPOINT, "off")
    assert C.configured() is None
    with pytest.raises(ValueError):
        C.ModelClient("file:///etc/passwd", "gemma4")
    # the audit asks no model unless told to
    report = audit(repo, repo / journeyman.INDEX, runner=recorded_scip, version="0.6.8")
    assert_returned_sites_uncontested(repo, report)
    assert "model_audit" not in report and all(c["model"] == [] for c in report["contested"])
    # --model-audit with nothing configured says so and stops
    monkeypatch.delenv(M.ENV_ENDPOINT)
    assert main(["audit", str(repo), str(repo / journeyman.INDEX), "--model-audit"]) == 2
    assert "The model audit is off" in capsys.readouterr().err


class _Stub(http.server.BaseHTTPRequestHandler):
    seen = []
    reply = None

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Stub.seen.append((self.path, dict(self.headers), body))
        status, payload = _Stub.reply
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def stub():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Stub.seen = []
    yield server
    server.shutdown()
    server.server_close()


def test_the_client_speaks_to_the_endpoint_alone(stub, monkeypatch, repo):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")              # a proxy would refuse: it is not used
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    url = f"http://127.0.0.1:{stub.server_address[1]}/v1"
    _Stub.reply = (200, {"choices": [{"message": {"content": "{}"}}], "usage": {"completion_tokens": 3}})
    client = C.ModelClient(url, "gemma4", key="local-key", timeout=10)
    text, usage = client.ask([{"role": "user", "content": "hi"}], max_tokens=50)
    assert (text, usage) == ("{}", {"completion_tokens": 3})
    path, headers, body = _Stub.seen[0]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer local-key"
    assert body["model"] == "gemma4" and body["temperature"] == 0 and body["max_tokens"] == 50
    _Stub.reply = (500, {"error": "boom"})
    with pytest.raises(M.Unavailable, match="HTTP 500"):
        client.ask([{"role": "user", "content": "hi"}])
    _Stub.reply = (200, {"nothing": True})
    with pytest.raises(M.Unavailable, match="no completion"):
        client.ask([{"role": "user", "content": "hi"}])
    with pytest.raises(M.Unavailable, match="could not be reached"):
        C.ModelClient("http://127.0.0.1:9/v1", "gemma4", timeout=5).ask([{"role": "user", "content": "hi"}])
    report = audit(repo, repo / journeyman.INDEX, runner=recorded_scip, version="0.6.8")
    assert_returned_sites_uncontested(repo, report)


def test_model_audit_run_reads_the_contests_recorded(repo, stub):
    index = repo / journeyman.INDEX
    report = audit(repo, index, runner=recorded_scip, version="0.6.8")
    assert_returned_sites_uncontested(repo, report)
    answer = RECORDED["answers"]["deco_ok.py:15"]["answer"]
    _Stub.reply = (200, {"choices": [{"message": {"content": answer}}], "usage": {}})
    url = f"http://127.0.0.1:{stub.server_address[1]}/v1"
    client = C.ModelClient(url, "gemma4")
    result = M.run(repo, index, client)
    text = "\n".join(M.report_lines(result))
    assert "asked about 2 contested calls" in text and len(_Stub.seen) == 2
    assert any("A model's reading, not proof" in line for c in result["contests"] for line in contest_lines(c))


def test_a_definition_line_tells_two_definitions_of_one_name_apart(repo):
    """deco.py defines post twice (at lines 1 and 10). A model naming Context Cloud's target at a surviving contest with
    a wrong line that is not another definition of it still takes its side; naming one of deco.post's two definitions
    by its line tells them apart."""
    wrong_line = ('{"trace": ["a"], "target": "deco_ok.audit_log", "definition": "deco_ok.py:6", "quoted": [{"file": '
                  '"deco_ok.py", "line": 6, "text": "    return audit_log"}]}')
    report = run(repo, Replay(answers={"deco_ok.py:15": wrong_line}))
    assert_returned_sites_uncontested(repo, report)
    [v] = by_site(report)["deco_ok.py:15"]["model"]
    assert (v["verdict"], v["target"], v["target_line"]) == ("context_cloud", "deco_ok.audit_log", 1)
    second_post = ('{"trace": ["a"], "target": "deco.post", "definition": "deco.py:10", "quoted": [{"file": '
                   '"deco_ok.py", "line": 6, "text": "    return audit_log"}]}')
    report = run(repo, Replay(answers={"deco_ok.py:15": second_post}), model_again=True)
    [v] = by_site(report)["deco_ok.py:15"]["model"]
    assert (v["verdict"], v["target"], v["target_file"], v["target_line"]) == ("neither", "deco.post", "deco.py", 10)
    # And when a candidate's name has a second definition in symbols (outside the candidate's AST span), naming that
    # second definition's line is `neither` rather than matching the candidate.
    store = Store(repo / journeyman.INDEX)
    try:
        with store.db:
            store.db.execute("INSERT INTO symbols (file, tier, symbol, symbol_kind, line, col, revision) "
                             "VALUES ('deco_ok.py', 'saved', 'deco_ok.audit_log', 'function', 14, 0, 1)")
        [c] = [c for c in contests(store.db, "saved") if c["trace"] == "deco_ok.py:15"]
        sources = M.Sources(store.db, repo)
        [_msgs, _inputs, found] = M.prompt(store.db, sources, c)
        # Only keep the first span (lines 1-2) on the candidate, as when the candidate refers to one definition
        found[0]["spans"] = [s for s in found[0]["spans"] if s["line"] == 1]
        other_def = ('{"trace": ["a"], "target": "deco_ok.audit_log", "definition": "deco_ok.py:14", "quoted": '
                     '[{"file": "deco_ok.py", "line": 6, "text": "    return audit_log"}]}')
        judged = M.judge(other_def, c, found, sources, store.db)
        assert (judged["verdict"], judged["target"], judged["target_line"]) == ("neither", "deco_ok.audit_log", 14)
    finally:
        store.close()


def test_what_shows_verdicts_imports_nothing_that_opens_a_connection():
    # The index imports model_audit wherever contests are shown, and the index ships in Journeyman's offline packs, whose
    # vendoring refuses any module that imports the network: only model_client.py may.
    import ast
    for module in ("model_audit", "edge_evidence", "store"):
        tree = ast.parse((Path(M.__file__).parent / f"{module}.py").read_text())
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        assert not {x for x in names if x.split(".")[0] in ("urllib", "http", "socket", "ssl")}, module
        assert "contextcloud.model_client" not in names, module
