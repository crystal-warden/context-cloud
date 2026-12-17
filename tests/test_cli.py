"""The `contextcloud` command: each subcommand on one small repository (a base class whose method an override
reaches, so there is a certain path, an unknown one and a function that reaches nothing)."""
import json
import sys
from pathlib import Path

import anyio
import pytest
from mcp import StdioServerParameters
from mcp.client.client import Client

from contextcloud import cli

SHOP = '''
class Gate:
    def check(self, token):
        raise NotImplementedError


class Strong(Gate):
    def check(self, token):
        return token == "ok"


def unlock(token):
    return Strong().check(token)


def enter(gate: Gate, token):
    return gate.check(token)


def greet(name):
    return "hello " + name


def front_door(token):
    return unlock(token)
'''


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("shop")
    (root / "shop").mkdir()
    (root / "shop" / "__init__.py").write_text("")
    (root / "shop" / "doors.py").write_text(SHOP)
    index = root / "out" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    return root, index


def run(capsys, *argv):
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_index_says_where_it_is_stored_and_how_long(tmp_path, capsys):
    root = tmp_path / "r"
    (root / "shop").mkdir(parents=True)
    (root / "shop" / "doors.py").write_text(SHOP)
    index = tmp_path / "kept" / "index.sqlite"
    code, out, _ = run(capsys, "index", str(root), "--index", str(index))
    assert code == 0 and index.is_file()
    assert str(index.resolve()) in out and " s\n" in out and "1 file: 1 new or changed" in out and "calls:" in out
    # a second index of the same files reads none again
    code, out, _ = run(capsys, "index", str(root), "--index", str(index))
    assert "1 file: 0 new or changed" in out


def test_status(repo, capsys):
    root, index = repo
    code, out, _ = run(capsys, "status", "--index", str(index))
    assert code == 0 and str(root.resolve()) in out and "revision" in out and "2 files" in out
    assert "certain" in out and "MB" in out


def test_no_index_is_said_plainly(tmp_path, capsys):
    code, _, err = run(capsys, "status", "--index", str(tmp_path / "none.sqlite"))
    assert code == 2 and "contextcloud index" in err


def test_calls(repo, capsys):
    _, index = repo
    code, out, _ = run(capsys, "calls", "unlock", "--index", str(index))
    assert code == 0 and out.startswith("calls  doors  unlock")
    assert "Strong.check  certain" in out
    assert "callers (1)" in out and "front_door" in out
    # a call through a parameter of a declared base class is not certain, and says why
    code, out, _ = run(capsys, "calls", "enter", "--index", str(index))
    assert "unknown" in out and "why  overridable" in out


def test_a_name_that_matches_nothing_or_many(repo, capsys):
    _, index = repo
    code, _, err = run(capsys, "calls", "no_such_function", "--index", str(index))
    assert code == 2 and "no function named" in err
    code, _, err = run(capsys, "calls", "check", "--index", str(index))
    assert code == 2 and "names 2 functions" in err and "Strong.check" in err


def test_reaches_certain_unknown_and_no(repo, capsys, tmp_path):
    _, index = repo
    code, out, _ = run(capsys, "reaches", "front_door", "--protected", "shop.doors.Strong.check", "--index", str(index))
    assert code == 0 and out.startswith("reaches  certain")
    assert "front_door" in out and "unlock" in out and "Strong.check" in out
    # the protected set may be a file of names
    names = tmp_path / "protected.txt"
    names.write_text("# the lock\nshop.doors.Strong.check\n")
    code, out, _ = run(capsys, "reaches", "front_door", "--protected", str(names), "--index", str(index))
    assert out.startswith("reaches  certain")
    # a call on a declared base class may run the override: unknown, with the reason and the weakest call
    code, out, _ = run(capsys, "reaches", "enter", "--protected", "shop.doors.Strong.check", "--index", str(index))
    assert out.startswith("reaches  unknown") and "unknown because  overridable" in out and "weakest" in out
    code, out, _ = run(capsys, "reaches", "greet", "--protected", "shop.doors.Strong.check", "--index", str(index))
    assert out.startswith("reaches  no ")


def test_reaches_refuses_a_protected_name_the_index_does_not_hold(repo, capsys):
    _, index = repo
    code, _, err = run(capsys, "reaches", "greet", "--protected", "shop.doors.nope", "--index", str(index))
    assert code == 2 and "names nothing in the index" in err


def test_why(repo, capsys):
    _, index = repo
    line = next(i for i, text in enumerate(SHOP.splitlines(), 1) if "return Strong().check" in text)
    code, out, _ = run(capsys, "why", f"shop/doors.py:{line}", "--index", str(index))
    assert code == 0 and "certain" in out and "rebound" in out and "breaks if" not in out
    line = next(i for i, text in enumerate(SHOP.splitlines(), 1) if "return gate.check" in text)
    code, out, _ = run(capsys, "why", f"shop/doors.py:{line}", "--index", str(index))
    assert code == 3 and "unknown" in out and "overridable" in out
    code, out, _ = run(capsys, "why", f"shop/doors.py:{line}", "--long", "--index", str(index))
    assert code == 3 and "downgraded by the `overridable` rule" in out
    code, _, err = run(capsys, "why", "shop/doors.py:1", "--index", str(index))
    assert code == 1 and "no call at" in err
    code, _, err = run(capsys, "why", "shop/doors.py", "--index", str(index))
    assert code == 2


def test_unknowns(repo, capsys):
    _, index = repo
    code, out, _ = run(capsys, "unknowns", "--top", "1", "--index", str(index))
    assert code == 0 and "calls are unknown" in out and "e.g. doors.py" in out
    assert out.count("e.g.") <= 3


def test_every_subcommand_has_a_one_line_help(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    lines = capsys.readouterr().out.splitlines()
    for name in ("index", "status", "calls", "reaches", "why", "unknowns", "between", "outline", "audit", "formats",
                 "serve-mcp"):
        # Python < 3.12.4's argparse mis-indents subcommand max width and wraps longer names' help to the next line.
        found = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            parts = stripped.split(None, 1)
            if parts and parts[0] == name:
                if len(parts) == 2:
                    found = True
                    break
                if i + 1 < len(lines) and lines[i + 1].strip():
                    if len(lines[i + 1]) - len(lines[i + 1].lstrip()) > len(line) - len(line.lstrip()):
                        found = True
                        break
        assert found, name


def test_audit_and_formats_subcommands(tmp_path, capsys):
    root = tmp_path / "r"
    (root / "shop").mkdir(parents=True)
    (root / "shop" / "doors.py").write_text(SHOP)
    index = tmp_path / "idx.sqlite"
    # audit with a missing binary returns exit 2 and JSON report
    code, out, _ = run(capsys, "audit", str(root), str(index), "--scip-python", str(tmp_path / "nope"), "--json")
    assert code == 2
    report = json.loads(out)
    assert report["status"] == "unavailable" and report["exit"] == 2
    # formats with recorded dumps on E1a runs through the same code as __main__
    e1a = Path("fixtures/formats/E1a")
    if (e1a / "repo").is_dir() and (e1a / "ast").is_dir():
        code, out, _ = run(capsys, "formats", str(e1a / "repo"), str(tmp_path / "fmt.sqlite"),
                           "--recorded", str(e1a / "ast"), "--json")
        report = json.loads(out)
        assert code == report["exit"] and report["exit"] in (0, 3) and "groups" in report


def test_serve_mcp_answers_over_stdio(repo):
    root, index = repo
    params = StdioServerParameters(command=sys.executable, args=["-m", "contextcloud.cli", "serve-mcp", "--index", str(index)])

    async def session():
        async with Client(params, read_timeout_seconds=120) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert {"reaches", "on_path", "context", "witness"} <= names
            result = await client.call_tool("reaches", {"source": "shop.doors.front_door", "goal": "shop.doors.Strong.check"})
            said = json.loads("".join(getattr(p, "text", "") for p in result.content))
            assert said["certainty"] == "certain"
    anyio.run(session)


# -- how the output looks: layout, colour, --long, --json -------------------------------------------------------------------

ESCAPE = "\x1b"


@pytest.fixture(autouse=True)
def plain_terminal(monkeypatch):
    """Output as a pipe gets it: no terminal, no NO_COLOR, no COLUMNS."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(cli, "_is_tty", lambda: False)


def line_of(text):
    return next(i for i, row in enumerate(SHOP.splitlines(), 1) if text in row)


GOLDEN_CALLS = """calls  doors  unlock

callees (2):
  doors  Strong        certain  doors.py:13
  doors  Strong.check  certain  doors.py:13

callers (1):
  doors  front_door  certain  doors.py:25
"""

GOLDEN_REACHES_CERTAIN = """reaches  certain   front_door → Strong.check

  doors  front_door    certain  doors.py:25
  ↓      unlock        certain  doors.py:13
  doors  Strong.check  protected
"""

GOLDEN_REACHES_UNKNOWN = """reaches  unknown   enter → Strong.check

  doors  enter         unknown  doors.py:17  ← weakest
  doors  Strong.check  protected

  unknown because  overridable
    gate is declared as Gate; 1 subclass overrides check, so it may run.   (--long for the full
    witness)
"""

GOLDEN_REACHES_NO = """reaches  no   greet → none of the 1 protected names

  no call path from it to the protected set, and no call it could not resolve names a protected
  function.
"""

GOLDEN_WHY_CERTAIN = """why  certain   doors.py:13
  unlock calls Strong → Strong

  rests on  rebound, patched, unbound, returned, parameter, descriptor, loaded   (--long for each
            one's evidence and what breaks it)
"""

GOLDEN_WHY_UNKNOWN = """why  unknown   doors.py:17
  enter calls gate.check

  unknown because  overridable
    gate is declared as Gate; 1 subclass overrides check, so it may run.   (--long for the full
    witness)
"""

GOLDEN_UNKNOWNS = """1 of 4 calls are unknown (25.0%)

     1  overridable
        The object's class is only declared, and subclasses override the method, so any override may
        run.
        e.g. doors.py:17  doors.enter calls gate.check
"""

PROTECTED = ("--protected", "shop.doors.Strong.check")


def test_piped_output_has_no_escape_codes_and_is_stable(repo, capsys):
    _, index = repo
    ix = ("--index", str(index))
    cases = [(("calls", "unlock"), GOLDEN_CALLS),
             (("reaches", "front_door", *PROTECTED), GOLDEN_REACHES_CERTAIN),
             (("reaches", "enter", *PROTECTED), GOLDEN_REACHES_UNKNOWN),
             (("reaches", "greet", *PROTECTED), GOLDEN_REACHES_NO),
             (("why", "shop/doors.py:13"), GOLDEN_WHY_CERTAIN),
             (("why", "shop/doors.py:17"), GOLDEN_WHY_UNKNOWN),
             (("unknowns",), GOLDEN_UNKNOWNS)]
    for argv, golden in cases:
        for _ in range(2):
            _, out, _ = run(capsys, *argv, *ix)
            assert out == golden, argv
            assert ESCAPE not in out
    for argv in (("status",), ("calls", "enter"), ("unknowns", "--top", "3")):
        assert ESCAPE not in run(capsys, *argv, *ix)[1]


def test_colour_by_certainty_and_links_only_on_a_terminal(repo, capsys, monkeypatch):
    root, index = repo
    monkeypatch.setattr(cli, "_is_tty", lambda: True)
    _, out, _ = run(capsys, "reaches", "enter", *PROTECTED, "--index", str(index))
    assert "\x1b[31munknown\x1b[0m" in out and "\x1b[1mprotected\x1b[0m" in out
    link = f"\x1b]8;;{(root.resolve() / 'shop' / 'doors.py').as_uri()}\x1b\\doors.py:17\x1b]8;;\x1b\\"
    assert link in out
    _, out, _ = run(capsys, "reaches", "front_door", *PROTECTED, "--index", str(index))
    assert "\x1b[32mcertain\x1b[0m" in out
    # a terminal that is told no: no colour and no links
    monkeypatch.setenv("NO_COLOR", "1")
    for argv in (("reaches", "enter", *PROTECTED), ("calls", "enter"), ("why", "shop/doors.py:17"), ("unknowns",), ("status",)):
        assert ESCAPE not in run(capsys, *argv, "--index", str(index))[1], argv
    monkeypatch.delenv("NO_COLOR")
    for argv in (("reaches", "enter", *PROTECTED), ("calls", "enter"), ("why", "shop/doors.py:17"), ("unknowns",), ("status",)):
        assert ESCAPE in run(capsys, *argv, "--index", str(index))[1], argv
        assert ESCAPE not in run(capsys, *argv, "--no-color", "--index", str(index))[1], argv
    # and a likely call is yellow
    assert cli.View.paint(cli.View(type("A", (), {"long": False, "json": False, "no_color": False})()), "likely", "likely") \
        == "\x1b[33mlikely\x1b[0m"


def test_wrapping_at_sixty_columns(repo, capsys, monkeypatch):
    _, index = repo
    monkeypatch.setenv("COLUMNS", "60")
    for argv in (("reaches", "enter", *PROTECTED), ("reaches", "greet", *PROTECTED), ("why", "shop/doors.py:17"),
                 ("why", "shop/doors.py:13"), ("unknowns",), ("calls", "unlock"), ("calls", "enter"),
                 ("status",), ("reaches", "enter", *PROTECTED, "--long"), ("why", "shop/doors.py:13", "--long")):
        _, out, _ = run(capsys, *argv, "--index", str(index))
        if argv[0] != "status":      # the index file's own path is one unbreakable word
            assert all(len(row) <= 60 for row in out.splitlines()), (argv, out)
    _, out, _ = run(capsys, "unknowns", "--index", str(index))
    assert "The object's class is only declared, and subclasses\n        override the method, so any override may run.\n" in out
    monkeypatch.setenv("COLUMNS", "100")
    assert "The object's class is only declared, and subclasses override the method, so any override may\n" in \
        run(capsys, "unknowns", "--index", str(index))[1]


def test_long_gives_the_full_names_and_witness(repo, capsys):
    _, index = repo
    ix = ("--index", str(index))
    _, out, _ = run(capsys, "reaches", "front_door", *PROTECTED, "--long", *ix)
    assert "shop.doors.front_door" in out and "shop.doors.unlock" in out and "shop.doors.Strong.check" in out
    assert "shop/doors.py:25:" in out and "call graph" in out
    _, out, _ = run(capsys, "reaches", "enter", *PROTECTED, "--long", *ix)
    assert "weakest call: shop.doors.enter -> shop.doors.Strong.check" in out and "detail: overridable: raw shop.doors.Gate.check" in out
    _, out, _ = run(capsys, "why", "shop/doors.py:13", "--long", *ix)
    assert "(certain)" in out and "[rebound] shop.doors.Strong has one definition" in out and "breaks if:" in out
    _, short, _ = run(capsys, "why", "shop/doors.py:13", *ix)
    assert "evidence:" not in short and "breaks if" not in short and "rests on  rebound, patched" in short
    _, out, _ = run(capsys, "calls", "unlock", "--long", *ix)
    assert out.startswith("calls  shop.doors.unlock") and "shop.doors.Strong.check" in out and "shop/doors.py:13:" in out
    _, out, _ = run(capsys, "unknowns", "--long", *ix)
    assert "shop/doors.py:17  shop.doors.enter calls gate.check" in out


def test_json_has_the_facts_of_the_text(repo, capsys):
    root, index = repo
    ix = ("--index", str(index))

    def js(*argv):
        code, out, _ = run(capsys, *argv, "--json", *ix)
        return code, json.loads(out)

    code, calls = js("calls", "enter")
    _, text, _ = run(capsys, "calls", "enter", *ix)
    assert calls["command"] == "calls" and calls["function"] == "shop.doors.enter" and calls["callers"] == []
    callee = calls["callees"][0]
    assert callee["name"] == "shop.doors.Gate.check" and callee["certainty"] == "unknown" and callee["reason"] == "overridable"
    assert callee["places"] == [{"file": "shop/doors.py", "line": line_of("return gate.check"), "col": callee["places"][0]["col"]}]
    assert f"doors.py:{callee['places'][0]['line']}" in text and "Gate.check" in text and "overridable" in text

    code, out = js("calls", "unlock")
    assert [c["name"] for c in out["callees"]] == ["shop.doors.Strong", "shop.doors.Strong.check"]
    assert out["callers"][0]["name"] == "shop.doors.front_door" and out["callers"][0]["certainty"] == "certain"

    code, out = js("reaches", "enter", *PROTECTED)
    _, text, _ = run(capsys, "reaches", "enter", *PROTECTED, *ix)
    assert code == 0 and out["certainty"] == "unknown" and out["reason"] == "overridable"
    assert out["from"] == "shop.doors.enter" and out["to"] == "shop.doors.Strong.check" and out["path"] == ["shop.doors.enter", "shop.doors.Strong.check"]
    assert out["engines"] == [] and out["engines_agree"] == 0 and out["engines_disagree"] == 0
    weak = out["weakest"]
    assert weak["file"] == "shop/doors.py" and weak["line"] == line_of("return gate.check") and "col" in weak
    assert out["witness"][0]["certainty"] == "unknown" and out["witness"][0]["caller"] == "shop.doors.enter"
    assert f"doors.py:{weak['line']}" in text and out["reason"] in text and "reaches  unknown" in text
    code, out = js("reaches", "front_door", *PROTECTED)
    assert out["certainty"] == "certain" and out["reason"] is None and len(out["witness"]) == 2
    assert out["engines"] == [] and out["engines_agree"] == 0 and out["engines_disagree"] == 0
    code, out = js("reaches", "greet", *PROTECTED)
    assert out["certainty"] == "no" and out["path"] == [] and out["witness"] == [] and out["to"] is None
    assert out["engines"] == [] and out["engines_agree"] == 0 and out["engines_disagree"] == 0

    code, out = js("why", "shop/doors.py:13")
    assert code == 0 and out["certainty"] == "certain" and out["certified"] and out["reason"] is None
    assert out["file"] == "shop/doors.py" and out["line"] == 13 and out["caller"] == "shop.doors.unlock"
    assert [a["rule"] for a in out["witness"]["assumptions"]][:2] == ["rebound", "patched"]
    assert all({"claim", "evidence", "breaks"} <= set(a) for a in out["witness"]["assumptions"])
    code, out = js("why", "shop/doors.py:17")
    assert code == 3 and out["certainty"] == "unknown" and out["reason"] == "overridable" and not out["certified"]
    assert out["call"] == "gate.check" and "overridable" in out["witness"]["reason"]

    code, out = js("unknowns")
    assert out["calls"] == 4 and out["unknown"] == 1 and out["percent"] == 25.0
    assert out["reasons"][0]["reason"] == "overridable" and out["reasons"][0]["count"] == 1
    example = out["reasons"][0]["examples"][0]
    assert example["file"] == "shop/doors.py" and example["line"] == 17 and example["caller"] == "shop.doors.enter"

    code, out = js("status")
    assert out["files"] == 2 and out["repository"] == str(root.resolve()) and out["calls"]["unknown"] == 1
    assert out["calls"]["total"] == 4 and out["revision"] >= 1


def test_json_index_and_errors(tmp_path, capsys):
    root = tmp_path / "r"
    (root / "shop").mkdir(parents=True)
    (root / "shop" / "doors.py").write_text(SHOP)
    index = tmp_path / "i" / "index.sqlite"
    code, out, _ = run(capsys, "index", str(root), "--index", str(index), "--json")
    said = json.loads(out)
    assert code == 0 and said["files"] == 1 and said["calls"]["total"] >= 4 and said["index"] == str(index.resolve())
    code, out, err = run(capsys, "calls", "nothing_here", "--index", str(index), "--json")
    assert code == 2 and out == "" and "no function named" in err


# -- between and outline: two modules of one small package ----------------------------------------------------------------------

GOVERNOR = '''from plant import ledger
from plant.ledger import Entry


def _clamp(n):
    return n if n > 0 else 0


def allow(n):
    n = _clamp(n)
    ledger.record(n)
    Entry(n)
    return ledger.pick(n)


def audit(gate: "ledger.Base", n):
    return gate.run(n)
'''

LEDGER = '''from plant import governor


class Base:
    def run(self, n):
        return n


class Loud(Base):
    def run(self, n):
        return n * 2


class Entry:
    def __init__(self, n):
        self.n = n


def record(n):
    return _tidy(n)


def _tidy(n):
    return n


def pick(n):
    return governor.allow(n)


def trim(n):
    return n
'''


@pytest.fixture(scope="module")
def plant(tmp_path_factory):
    root = tmp_path_factory.mktemp("plant")
    (root / "plant" / "sub").mkdir(parents=True)
    (root / "plant" / "__init__.py").write_text("")
    (root / "plant" / "sub" / "__init__.py").write_text("")
    (root / "plant" / "governor.py").write_text(GOVERNOR)
    (root / "plant" / "ledger.py").write_text(LEDGER)
    (root / "plant" / "sub" / "other.py").write_text("def go(n):\n    return n\n")
    index = root / "out" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    return root, index


def between_json(capsys, index, a, b, *more):
    code, out, err = run(capsys, "between", a, b, "--index", str(index), "--json", *more)
    assert code == 0, err
    return json.loads(out)


def test_between_reports_the_calls_both_ways_with_certainty(plant, capsys):
    _, index = plant
    said = between_json(capsys, index, "plant.governor", "plant.ledger")
    assert said["command"] == "between" and said["a"] == "plant.governor" and said["b"] == "plant.ledger"
    forward, back = said["a_to_b"], said["b_to_a"]
    assert forward["counts"] == {"total": 5, "certain": 4, "likely": 0, "unknown": 1}
    assert back["counts"] == {"total": 1, "certain": 1, "likely": 0, "unknown": 0}
    pairs = [(e["caller"], e["callee"], e["certainty"], e["file"], e["line"]) for e in forward["edges"]]
    assert ("plant.governor.allow", "plant.ledger.record", "certain", "plant/governor.py", 11) in pairs
    assert ("plant.governor.audit", "plant.ledger.Base.run", "unknown", "plant/governor.py", 17) in pairs
    assert [e["certainty"] for e in forward["edges"]] == ["certain"] * 4 + ["unknown"]
    assert [(e["caller"], e["callee"], e["line"]) for e in back["edges"]] == [
        ("plant.ledger.pick", "plant.governor.allow", 28)]


def test_between_text_says_each_edge_with_its_place(plant, capsys):
    _, index = plant
    code, out, _ = run(capsys, "between", "plant.governor", "plant.ledger", "--index", str(index))
    assert code == 0 and out.startswith("between  plant.governor  and  plant.ledger")
    assert "plant.governor calls plant.ledger  (5  certain 4  likely 0  unknown 1)" in out
    assert "governor.allow → ledger.record" in out and "certain  governor.py:11" in out
    assert "governor.audit → ledger.Base.run" in out and "unknown  governor.py:17" in out
    assert "plant.ledger calls plant.governor  (1  certain 1" in out


def test_between_does_not_count_calls_inside_either_side(plant, capsys):
    _, index = plant
    said = between_json(capsys, index, "plant.governor", "plant.ledger")
    names = {n for part in ("a_to_b", "b_to_a") for e in said[part]["edges"] for n in (e["caller"], e["callee"])}
    assert not names & {"plant.governor._clamp", "plant.ledger._tidy"}
    # the call of _clamp is inside governor, and of _tidy inside ledger, so neither pair has an edge to itself
    assert all(e["caller"].startswith("plant.governor") for e in said["a_to_b"]["edges"])
    assert all(e["caller"].startswith("plant.ledger") for e in said["b_to_a"]["edges"])


def test_between_lists_the_imports_on_their_own(plant, capsys):
    _, index = plant
    said = between_json(capsys, index, "plant.governor", "plant.ledger")
    forward = said["imports"]["a_to_b"]
    assert forward["counts"]["total"] == 2
    assert [(e["importer"], e["imports"], e["line"]) for e in forward["edges"]] == [
        ("plant.governor", "plant.ledger", 1), ("plant.governor", "plant.ledger.Entry", 2)]
    assert said["imports"]["b_to_a"]["counts"]["total"] == 1
    code, out, _ = run(capsys, "between", "plant.governor", "plant.ledger", "--index", str(index))
    assert "plant.governor imports plant.ledger  2" in out and "governor.py:2" in out


def test_between_takes_a_package_a_prefix_and_a_file_path(plant, capsys):
    root, index = plant
    whole = between_json(capsys, index, "plant.governor", "plant.ledger")
    for given in ("plant/governor.py", "./plant/governor.py", str(root / "plant" / "governor.py")):
        said = between_json(capsys, index, given, "plant.ledger")
        assert said["a"] == "plant.governor"
        assert said["a_to_b"] == whole["a_to_b"] and said["b_to_a"] == whole["b_to_a"]
    # a package holds its submodules, a class is a name prefix
    assert between_json(capsys, index, "plant.governor", "plant.sub")["a_to_b"]["counts"]["total"] == 0
    only = between_json(capsys, index, "plant.governor", "plant.ledger.Entry")["a_to_b"]
    assert {e["callee"] for e in only["edges"]} == {"plant.ledger.Entry.__init__"} | {"plant.ledger.Entry"}


def test_between_refuses_names_that_overlap(plant, capsys):
    _, index = plant
    for a, b in (("plant", "plant.ledger"), ("plant.ledger", "plant.ledger"), ("plant.ledger.Entry", "plant.ledger"),
                 ("plant/ledger.py", "plant.ledger")):
        code, out, err = run(capsys, "between", a, b, "--index", str(index), "--json")
        assert code == 2 and out == "" and "overlap" in err, (a, b)


def test_between_says_when_a_name_matches_nothing_and_suggests_near_names(plant, capsys):
    _, index = plant
    code, out, err = run(capsys, "between", "plant.governor", "plant.Ledgre", "--index", str(index))
    assert code == 2 and out == "" and "no module, package or name named 'plant.Ledgre'" in err
    code, _, err = run(capsys, "between", "plant.governor", "other.LEDGER", "--index", str(index))
    assert code == 2 and "near names:" in err and "  plant.ledger" in err
    code, _, err = run(capsys, "between", "plant.governor", "plant/Ledger.py", "--index", str(index))
    assert code == 2 and "no file named" in err and "  plant.ledger" in err
    code, _, err = run(capsys, "between", "plant.governor", "zzz", "--index", str(index))
    assert code == 2 and "near names" not in err
    # at most five suggestions
    code, _, err = run(capsys, "between", "plant.governor", "x.go", "--index", str(index))
    assert err.count("\n  ") <= 5


def test_between_caps_the_listed_edges_and_keeps_the_true_counts(plant, capsys, monkeypatch):
    from contextcloud import modulequery
    _, index = plant
    monkeypatch.setattr(modulequery, "CAP", 2)
    said = between_json(capsys, index, "plant.governor", "plant.ledger")
    part = said["a_to_b"]
    assert said["cap"] == 2 and part["shown"] == 2 and len(part["edges"]) == 2 and part["truncated"] is True
    assert part["counts"]["total"] == 5 and part["counts"]["unknown"] == 1
    assert said["b_to_a"]["truncated"] is False and said["imports"]["a_to_b"]["counts"]["total"] == 2
    code, out, _ = run(capsys, "between", "plant.governor", "plant.ledger", "--index", str(index))
    assert "(5  certain 4  likely 0  unknown 1)" in out and "... and 3 more calls (--all lists every one)" in out
    assert "audit" not in out
    everything = between_json(capsys, index, "plant.governor", "plant.ledger", "--all")
    assert everything["cap"] is None and len(everything["a_to_b"]["edges"]) == 5 and not everything["a_to_b"]["truncated"]
    code, out, _ = run(capsys, "between", "plant.governor", "plant.ledger", "--index", str(index), "--all")
    assert "more" not in out and "governor.audit → ledger.Base.run" in out


def outline_json(capsys, index, x, *more):
    code, out, err = run(capsys, "outline", x, "--index", str(index), "--json", *more)
    assert code == 0, err
    return json.loads(out)


def test_outline_of_a_module_lists_its_symbols_by_line(plant, capsys):
    _, index = plant
    said = outline_json(capsys, index, "plant.ledger")
    assert said["command"] == "outline" and said["name"] == "plant.ledger" and said["kind"] == "module"
    assert "submodules" not in said
    rows = [(s["name"], s["kind"], s["file"], s["line"]) for s in said["symbols"]]
    assert rows[:3] == [("plant.ledger.Base", "class", "plant/ledger.py", 4),
                        ("plant.ledger.Base.run", "method", "plant/ledger.py", 5),
                        ("plant.ledger.Loud", "class", "plant/ledger.py", 9)]
    assert ("plant.ledger.pick", "function", "plant/ledger.py", 27) in rows
    assert [r[3] for r in rows] == sorted(r[3] for r in rows)
    # parameters belong to their function, not to the module
    assert said["count"] == len(rows) == 10 and not any(r[1] == "parameter" for r in rows)
    code, out, _ = run(capsys, "outline", "plant.ledger", "--index", str(index))
    assert out.startswith("outline  plant.ledger  (module, 10 symbols)")
    assert "ledger.Base.run" in out and "method" in out and "ledger.py:5" in out


def test_outline_of_a_file_is_its_module(plant, capsys):
    root, index = plant
    said = outline_json(capsys, index, "plant/governor.py")
    assert said["kind"] == "file" and said["name"] == "plant.governor"
    assert [s["name"] for s in said["symbols"]] == ["plant.governor._clamp", "plant.governor.allow", "plant.governor.audit"]
    assert outline_json(capsys, index, str(root / "plant" / "governor.py"))["symbols"] == said["symbols"]


def test_outline_of_a_package_counts_each_submodule(plant, capsys):
    _, index = plant
    said = outline_json(capsys, index, "plant")
    assert said["kind"] == "package" and said["count"] == 14
    assert said["submodules"] == [{"module": "plant.governor", "symbols": 3}, {"module": "plant.ledger", "symbols": 10},
                                  {"module": "plant.sub.other", "symbols": 1}]
    files = [s["file"] for s in said["symbols"]]
    assert files == sorted(files)
    code, out, _ = run(capsys, "outline", "plant", "--index", str(index))
    assert "(package, 14 symbols)" in out and "submodules:" in out
    assert "governor" in out and "sub.other  1" in out


def test_outline_not_found_suggests_near_names(plant, capsys):
    _, index = plant
    code, out, err = run(capsys, "outline", "plant.Governer", "--index", str(index))
    assert code == 2 and out == "" and "no module, package or name named 'plant.Governer'" in err
    code, _, err = run(capsys, "outline", "GOVERNOR", "--index", str(index))
    assert code == 2 and "  plant.governor" in err
    code, _, err = run(capsys, "outline", "src/governor.py", "--index", str(index))
    assert code == 2 and "no file named" in err and "  plant.governor" in err


def test_outline_caps_the_listing_and_keeps_the_true_count(plant, capsys, monkeypatch):
    from contextcloud import modulequery
    _, index = plant
    monkeypatch.setattr(modulequery, "CAP", 4)
    said = outline_json(capsys, index, "plant")
    assert said["cap"] == 4 and said["shown"] == 4 and len(said["symbols"]) == 4 and said["truncated"] is True
    assert said["count"] == 14 and sum(m["symbols"] for m in said["submodules"]) == 14
    code, out, _ = run(capsys, "outline", "plant", "--index", str(index))
    assert "(package, 14 symbols)" in out and "... and 10 more symbols (--all lists every one)" in out
    everything = outline_json(capsys, index, "plant", "--all")
    assert everything["cap"] is None and len(everything["symbols"]) == 14 and not everything["truncated"]


def test_serve_mcp_answers_between_and_outline(plant):
    _, index = plant
    params = StdioServerParameters(command=sys.executable, args=["-m", "contextcloud.cli", "serve-mcp", "--index", str(index)])

    async def ask(client, tool, arguments):
        result = await client.call_tool(tool, arguments)
        return json.loads("".join(getattr(p, "text", "") for p in result.content))

    async def session():
        async with Client(params, read_timeout_seconds=120) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert {"between", "outline"} <= names
            said = await ask(client, "between", {"a": "plant.governor", "b": "plant.ledger"})
            assert said["a_to_b"]["counts"] == {"total": 5, "certain": 4, "likely": 0, "unknown": 1}
            assert said["b_to_a"]["counts"]["total"] == 1 and said["imports"]["a_to_b"]["counts"]["total"] == 2
            assert said["cap"] == 50
            lifted = await ask(client, "between", {"a": "plant/governor.py", "b": "plant.ledger", "all": True})
            assert lifted["cap"] is None and len(lifted["a_to_b"]["edges"]) == 5
            overlap = await ask(client, "between", {"a": "plant", "b": "plant.ledger"})
            assert "overlap" in overlap["error"]
            missing = await ask(client, "outline", {"x": "plant.LEDGER"})
            assert "plant.ledger" in missing["suggestions"]
            package = await ask(client, "outline", {"x": "plant"})
            assert package["kind"] == "package" and package["count"] == 14 and len(package["submodules"]) == 3
            assert (await ask(client, "outline", {"x": "plant.ledger", "all": True}))["count"] == 10
    anyio.run(session)


JOBS = '''
def guard(handler, key):
    handler.run()
    return TABLE[key]()


class Job:
    def run(self):
        return 1


def other():
    return 2


def spare(table, key):
    return table[key]()


TABLE = {"x": other}
'''


def test_reaches_reverse_asks_whether_the_protected_set_reaches_the_function(repo, capsys, tmp_path):
    _, index = repo

    def reverse(fn, protected, where=index):
        code, out, err = run(capsys, "reaches", fn, "--reverse", "--json", "--protected", protected, "--index", str(where))
        assert code == 0, err
        return json.loads(out)

    found = reverse("Strong.check", "shop.doors.unlock")           # unlock calls Strong().check
    assert found["direction"] == "reverse" and found["certainty"] == "certain"
    assert found["path"] == ["shop.doors.unlock", "shop.doors.Strong.check"]
    assert reverse("front_door", "shop.doors.unlock")["certainty"] == "no"      # it calls unlock, not the other way
    assert reverse("unlock", "shop.doors.unlock")["path"] == ["shop.doors.unlock"]   # protected itself
    assert reverse("Strong.check", "shop.doors.enter")["certainty"] == "unknown"    # gate.check may run the override
    code, out, _ = run(capsys, "reaches", "front_door", "--reverse", "--protected", "shop.doors.unlock", "--index",
                       str(index))
    assert out.startswith("reached  no ")
    # the forward answer carries no direction key, as before
    code, out, _ = run(capsys, "reaches", "front_door", "--json", "--protected", "shop.doors.unlock", "--index", str(index))
    assert "direction" not in json.loads(out)
    root = tmp_path / "jobs"
    (root / "jobs").mkdir(parents=True)
    (root / "jobs" / "__init__.py").write_text("")
    (root / "jobs" / "work.py").write_text(JOBS)
    jobs = tmp_path / "jobs-index" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(jobs)]) == 0
    capsys.readouterr()
    # an unresolved call in the protected reach that names the function by its last name may run it
    named = reverse("Job.run", "jobs.work.guard", jobs)
    assert named["certainty"] == "unknown" and named["path"] == ["jobs.work.guard", "jobs.work.Job.run"]
    assert reverse("other", "jobs.work.guard", jobs)["certainty"] == "certain"    # run through the table, by value flow
    # the unresolved call may also run a function bound to its name in a way the index cannot see, so a function no
    # name reaches reads `unknown` too (second recheck, finding D)
    spare = reverse("spare", "jobs.work.guard", jobs)
    assert spare["certainty"] == "unknown" and spare["reason"] == "unnamed_call"


def test_calls_lists_subscript_call_without_column(tmp_path, capsys):
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    src = (
        "def prepare(token):\n"
        "    return token\n"
        "\n"
        "def dispatch(handlers, kind, token):\n"
        "    cleaned = prepare(token)\n"
        "    return handlers[kind](cleaned)\n"
    )
    (root / "app" / "dispatch.py").write_text(src)
    index = tmp_path / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    capsys.readouterr()

    code, out, err = run(capsys, "calls", "dispatch", "--index", str(index))
    assert code == 0 and err == ""
    assert "callees (2):" in out
    assert "prepare" in out and "dispatch.py:5" in out
    assert "subscript" in out and "dispatch.py:6" in out and "(no known target)" in out
    assert ":None" not in out

    code, out_long, err = run(capsys, "calls", "dispatch", "--long", "--index", str(index))
    assert code == 0 and err == ""
    assert "app/dispatch.py:5:" in out_long
    assert "app/dispatch.py:6 " in out_long and "app/dispatch.py:6:" not in out_long
    assert ":None" not in out_long

    code, out_json, err = run(capsys, "calls", "dispatch", "--json", "--index", str(index))
    assert code == 0 and err == ""
    said = json.loads(out_json)
    assert said["function"] == "app.dispatch.dispatch"
    by_name = {c["name"]: c for c in said["callees"]}
    assert "subscript" in by_name
    sub = by_name["subscript"]
    assert sub["resolved"] is False and sub["certainty"] == "unknown"
    assert sub["places"] == [{"file": "app/dispatch.py", "line": 6, "col": None}]
    assert by_name["app.dispatch.prepare"]["places"][0]["line"] == 5
    assert isinstance(by_name["app.dispatch.prepare"]["places"][0]["col"], int)


def test_reaches_maps_locals_protected_names_and_refuses_unknowns(tmp_path, capsys):
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    src = (
        "def make():\n"
        "    def inner(x):\n"
        "        return x\n"
        "    return inner\n"
        "\n"
        "def outer():\n"
        "    def mid():\n"
        "        def deep(x):\n"
        "            return x\n"
        "        return deep\n"
        "    return mid()\n"
        "\n"
        "def use_inner(x):\n"
        "    fn = make()\n"
        "    return fn(x)\n"
        "\n"
        "def use_deep(x):\n"
        "    fn = outer()\n"
        "    return fn(x)\n"
        "\n"
        "def idle(x):\n"
        "    return x\n"
    )
    (root / "app" / "auth.py").write_text(src)
    index = tmp_path / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    capsys.readouterr()

    # single .<locals>. matches index spelling for both text and json (reaching and non-reaching)
    # `idle` reads `unknown`: `inner` is read as a value (`return inner`), so it is implicitly run and in every forward
    # closure, since a value may be bound under a special name the index cannot see
    for fn, expected_cert in (("use_inner", "certain"), ("idle", "unknown")):
        code_a, out_a, err_a = run(capsys, "reaches", fn, "--protected", "app.auth.make.inner", "--index", str(index))
        code_b, out_b, err_b = run(capsys, "reaches", fn, "--protected", "app.auth.make.<locals>.inner", "--index", str(index))
        assert code_a == code_b == 0 and err_a == err_b == ""
        assert out_b == out_a

        code_ja, out_ja, _ = run(capsys, "reaches", fn, "--protected", "app.auth.make.inner", "--json", "--index", str(index))
        code_jb, out_jb, _ = run(capsys, "reaches", fn, "--protected", "app.auth.make.<locals>.inner", "--json", "--index", str(index))
        assert code_ja == code_jb == 0
        assert json.loads(out_jb) == json.loads(out_ja)
        assert json.loads(out_jb)["certainty"] == expected_cert
        assert json.loads(out_jb)["protected"] == ["app.auth.make.inner"]

    # protected file and multiple .<locals>. segments map identically too
    names = tmp_path / "protected.txt"
    names.write_text("app.auth.make.<locals>.inner\n")
    code_f, out_f, _ = run(capsys, "reaches", "use_inner", "--protected", str(names), "--json", "--index", str(index))
    code_d, out_d, _ = run(capsys, "reaches", "use_inner", "--protected", "app.auth.make.inner", "--json", "--index", str(index))
    assert code_f == code_d == 0 and json.loads(out_f) == json.loads(out_d)

    code_da, out_da, _ = run(capsys, "reaches", "use_deep", "--protected", "app.auth.outer.mid.deep", "--json", "--index", str(index))
    code_db, out_db, _ = run(capsys, "reaches", "use_deep", "--protected", "app.auth.outer.<locals>.mid.<locals>.deep", "--json", "--index", str(index))
    assert code_da == code_db == 0 and json.loads(out_db) == json.loads(out_da)
    assert json.loads(out_db)["protected"] == ["app.auth.outer.mid.deep"]

    # a .<locals>. name that still matches nothing after mapping keeps today's refusal
    for bad in ("app.auth.make.<locals>.nope", "app.auth.make.<locals>"):
        code, out, err = run(capsys, "reaches", "use_inner", "--protected", bad, "--index", str(index))
        assert code == 2 and out == "" and "names nothing in the index" in err and bad in err




def test_a_stub_only_call_says_which_stub_it_found_and_that_the_installed_code_was_not_checked():
    """A synthetic unknown whose witness names a stub-only method says so in its one sentence, not the dataclass text."""
    from contextcloud.cli import _explain
    note = ("synthetic: raw django.db.models.query._BaseQuerySet.get; django.db.models.query._BaseQuerySet is defined "
            "only in a stub inside Jedi's own folder (its plugin's), which no program runs")
    said = _explain("synthetic", note, "Topic.objects.get")
    assert said.startswith("get was found only in a type stub, as django.db.models.query._BaseQuerySet.get")
    assert "installed code that runs could not be checked" in said and "dataclass" not in said
    nearest = note + "; the workspace's app.models.QuerySet.get is the nearest definition"
    assert _explain("synthetic", nearest, "Topic.objects.get").endswith(
        "the nearest definition here is app.models.QuerySet.get.")


def test_a_synthetic_unknown_without_a_stub_witness_keeps_the_general_sentence():
    from contextcloud.cli import REASON_TEXT, _explain
    assert _explain("synthetic", None, "point.replace") == REASON_TEXT["synthetic"]
    assert "dataclass" in REASON_TEXT["synthetic"] and "type stub" in REASON_TEXT["synthetic"]


def test_a_repository_of_several_packages_keeps_module_names_and_file_paths_whole(tmp_path, capsys):
    """A project package, an app and a manage.py, as a Django project lays them out: two urls.py files must not both
    print as urls.py, and the blog package's views module keeps its package name."""
    root = tmp_path / "site"
    for package in ("blog", "config"):
        (root / package).mkdir(parents=True)
        (root / package / "__init__.py").write_text("")
        (root / package / "urls.py").write_text("def route(name):\n    return name\n")
    (root / "blog" / "views.py").write_text("from blog.urls import route\n\n\ndef home():\n    return route('home')\n")
    (root / "manage.py").write_text("def main():\n    return 0\n")
    index = tmp_path / "out" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    capsys.readouterr()
    code, out, _ = run(capsys, "calls", "blog.views.home", "--index", str(index), "--no-color")
    assert code == 0 and out.startswith("calls  blog.views  home")
    assert "blog/views.py:5" in out and "blog.urls" in out


def test_one_package_beside_its_tests_still_drops_the_shared_prefix(repo, capsys):
    _, index = repo
    code, out, _ = run(capsys, "calls", "shop.doors.unlock", "--index", str(index), "--no-color")
    assert code == 0 and out.startswith("calls  doors  unlock")


def test_a_call_outside_the_repository_is_marked_short_and_explained_once(tmp_path, capsys):
    root = tmp_path / "r"
    (root / "shop").mkdir(parents=True)
    (root / "shop" / "__init__.py").write_text("")
    (root / "shop" / "dump.py").write_text("import json\n\n\ndef dump(order):\n    return json.dumps(order)\n")
    index = tmp_path / "out" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    capsys.readouterr()
    code, out, _ = run(capsys, "calls", "shop.dump.dump", "--index", str(index), "--no-color")
    assert code == 0
    row = next(line for line in out.splitlines() if "json.dumps" in line)
    assert row.rstrip().endswith("[outside]") and "certain" in row
    assert out.count("[outside]  the target is in an installed package or the standard library") == 1
