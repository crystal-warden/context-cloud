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
    for name in ("index", "status", "calls", "reaches", "why", "unknowns", "audit", "formats", "serve-mcp"):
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
    weak = out["weakest"]
    assert weak["file"] == "shop/doors.py" and weak["line"] == line_of("return gate.check") and "col" in weak
    assert out["witness"][0]["certainty"] == "unknown" and out["witness"][0]["caller"] == "shop.doors.enter"
    assert f"doors.py:{weak['line']}" in text and out["reason"] in text and "reaches  unknown" in text
    code, out = js("reaches", "front_door", *PROTECTED)
    assert out["certainty"] == "certain" and out["reason"] is None and len(out["witness"]) == 2
    code, out = js("reaches", "greet", *PROTECTED)
    assert out["certainty"] == "no" and out["path"] == [] and out["witness"] == [] and out["to"] is None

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
