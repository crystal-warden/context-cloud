"""A command that only reads never writes the index: not its bytes, its size or modified time, and no -wal or -shm is
made beside it. That holds for an index of the current schema, an index made by an older version (read from a copy in
memory that is brought up to date), an index that is read only, and the MCP server's read tools."""
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

import anyio
import pytest
from mcp import StdioServerParameters
from mcp.client.client import Client

from contextcloud import cli
from contextcloud.store import Store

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
OTHER = "from shop import doors\n\n\ndef open_up(token):\n    return doors.unlock(token)\n"
PROTECTED = "shop.doors.Strong.check"
CONTRACT = {"format": None, "statements": [{"statement": "no_rebinding"}]}


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


def make_repo(tmp_path):
    root = tmp_path / "repo"
    (root / "shop").mkdir(parents=True)
    (root / "shop" / "__init__.py").write_text("")
    (root / "shop" / "doors.py").write_text(SHOP)
    (root / "shop" / "lobby.py").write_text(OTHER)
    index = tmp_path / "kept" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    return root, index


def line_of(root, text):
    return next(i for i, row in enumerate((root / "shop" / "doors.py").read_text().splitlines(), 1) if text in row)


def commands(root, index, tmp_path):
    from contextcloud import contracts
    contract = tmp_path / "contract.json"
    contract.write_text(json.dumps({"format": contracts.FORMAT, "statements": [{"statement": "no_rebinding"}]}))
    where = ["--index", str(index), "--json"]
    return {
        "status": ["status", *where],
        "calls": ["calls", "unlock", *where],
        "reaches": ["reaches", "front_door", "--protected", PROTECTED, *where],
        "reaches reverse": ["reaches", PROTECTED, "--reverse", "--protected", PROTECTED, *where],
        "contracts": ["contracts", "--contract", str(contract), *where],
        "between": ["between", "shop.doors", "shop.lobby", *where],
        "outline": ["outline", "shop.doors", *where],
        "why": ["why", f"shop/doors.py:{line_of(root, 'return Strong()')}", *where],
        "unknowns": ["unknowns", *where],
    }


def state(index):
    """What the index file is, as another process keying on it would see: its bytes, size, mtime, and its neighbours."""
    found = {"listing": sorted(os.listdir(index.parent))}
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(index) + suffix)
        found[suffix] = ((hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_size, path.stat().st_mtime_ns)
                         if path.exists() else None)
    return found


def older_schema(index):
    """An index made before the framework entries, the other engines' answers and the model's verdicts existed."""
    db = sqlite3.connect(index)
    for statement in ("DROP INDEX IF EXISTS framework_entries_target", "DROP TABLE framework_entries",
                      "DROP TABLE edge_evidence", "DROP TABLE model_verdicts"):
        try:
            db.execute(statement)
        except sqlite3.OperationalError:
            pass
    db.commit()
    db.execute("VACUUM")
    db.close()


def tables(index):
    db = sqlite3.connect(f"file:{index}?immutable=1", uri=True)
    try:
        return {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        db.close()


def without_size(out):
    """`status` says how big the file is, which an older index's rebuilt copy changes by itself."""
    return re.sub(r'"bytes": \d+', '"bytes": 0', out)


def answers(capsys, argv):
    capsys.readouterr()
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.mark.parametrize("name", ["status", "calls", "reaches", "reaches reverse", "contracts", "between", "outline",
                                  "why", "unknowns"])
def test_a_read_command_writes_nothing(tmp_path, capsys, name):
    root, index = make_repo(tmp_path)
    argv = commands(root, index, tmp_path)[name]
    before = state(index)
    code, out, err = answers(capsys, argv)
    assert code in (0, 3) and out.strip(), err
    assert state(index) == before


@pytest.mark.parametrize("name", ["status", "calls", "reaches", "reaches reverse", "contracts", "between", "outline",
                                  "why", "unknowns"])
def test_an_index_of_an_older_schema_is_answered_right_and_not_written(tmp_path, capsys, name):
    root, index = make_repo(tmp_path)
    argv = commands(root, index, tmp_path)[name]
    code, expected, _ = answers(capsys, argv)
    older_schema(index)
    assert "framework_entries" not in tables(index)
    before = state(index)
    code_old, out, err = answers(capsys, argv)
    assert (code_old, without_size(out)) == (code, without_size(expected)), err
    assert state(index) == before and "framework_entries" not in tables(index)


def test_an_index_whose_framework_entries_still_carry_the_old_limit_is_read_as_it_is(tmp_path, capsys):
    root, index = make_repo(tmp_path)
    db = sqlite3.connect(index)
    db.execute("DROP INDEX IF EXISTS framework_entries_target")
    db.execute("DROP TABLE framework_entries")
    db.execute("CREATE TABLE framework_entries (file TEXT NOT NULL, tier TEXT NOT NULL, line INTEGER NOT NULL,"
               " kind TEXT NOT NULL CHECK (kind IN ('route_function', 'route_class', 'include', 'app')),"
               " module TEXT NOT NULL, declared_by TEXT, pattern TEXT, route_name TEXT, target TEXT NOT NULL,"
               " may_run TEXT NOT NULL DEFAULT '[]', reached TEXT)")
    db.commit()
    db.close()
    before = state(index)
    code, out, err = answers(capsys, ["calls", "unlock", "--index", str(index), "--json"])
    assert code == 0 and json.loads(out)["callees"], err
    assert state(index) == before


@pytest.mark.parametrize("old", [False, True])
def test_a_read_only_index_in_a_read_only_directory_still_answers(tmp_path, capsys, old):
    root, index = make_repo(tmp_path)
    if old:
        older_schema(index)
    argvs = commands(root, index, tmp_path)
    expected = {name: answers(capsys, argv) for name, argv in argvs.items()}
    index.chmod(0o400)
    index.parent.chmod(0o500)
    try:
        before = state(index)
        for name, argv in argvs.items():
            assert answers(capsys, argv) == expected[name], name
        assert state(index) == before
    finally:
        index.parent.chmod(0o700)
        index.chmod(0o600)


def test_an_index_with_a_write_ahead_log_is_read_from_a_copy(tmp_path, capsys):
    root, index = make_repo(tmp_path)
    holder = sqlite3.connect(index)
    holder.execute("PRAGMA journal_mode=WAL")
    holder.execute("INSERT OR REPLACE INTO meta VALUES ('probe', '1')")
    holder.commit()
    try:
        before = state(index)
        assert before["-wal"] is not None
        code, out, err = answers(capsys, ["calls", "unlock", "--index", str(index), "--json"])
        assert code == 0 and out.strip(), err
        assert state(index) == before
    finally:
        holder.close()


def test_the_open_of_a_current_index_is_one_direct_connection_not_a_copy(tmp_path):
    _, index = make_repo(tmp_path)
    store = Store.read_only(index)
    try:
        assert store.db.execute("PRAGMA database_list").fetchone()[2] == str(index)
        with pytest.raises(sqlite3.OperationalError):
            store.db.execute("INSERT INTO meta VALUES ('x', 'y')")
    finally:
        store.close()


def test_the_open_of_an_older_index_is_a_copy_in_memory(tmp_path):
    _, index = make_repo(tmp_path)
    older_schema(index)
    store = Store.read_only(index)
    try:
        assert store.db.execute("PRAGMA database_list").fetchone()[2] == ""
        assert store.db.execute("SELECT count(*) FROM framework_entries").fetchone() == (0,)
    finally:
        store.close()


def test_a_command_that_indexes_still_writes(tmp_path):
    root, index = make_repo(tmp_path)
    before = state(index)
    (root / "shop" / "doors.py").write_text(SHOP + "\n\ndef extra():\n    return greet('x')\n")
    assert cli.main(["index", str(root), "--index", str(index)]) == 0
    assert state(index)[""] != before[""]


def text(result) -> str:
    return "".join(getattr(part, "text", "") for part in result.content)


READ_TOOLS = [
    ("context", {"focus": "shop.doors.unlock"}),
    ("context", {"focus": "shop.doors.unlock", "witness": True}),
    ("where", {"symbol": "shop.doors.unlock"}),
    ("search", {"name": "unlock"}),
    ("contested", {}),
    ("model_audit", {"ask": False}),
    ("on_path", {"sources": ["shop.doors.front_door"], "targets": [PROTECTED]}),
    ("reaches", {"source": "shop.doors.front_door", "goal": PROTECTED}),
    ("between", {"a": "shop.doors", "b": "shop.lobby"}),
    ("outline", {"x": "shop.doors"}),
]


@pytest.mark.parametrize("old", [False, True])
def test_the_mcp_read_tools_write_nothing_and_a_save_then_writes(tmp_path, old):
    root, index = make_repo(tmp_path)
    if old:
        older_schema(index)
    line = line_of(root, "return Strong()")
    params = StdioServerParameters(command=sys.executable, args=[
        "-m", "contextcloud.mcp_server", "--repo", str(root), "--index", str(index)],
        env={**os.environ, "HOME": os.environ["HOME"]})
    before = state(index)

    async def session():
        async with Client(params, read_timeout_seconds=120) as client:
            for tool, arguments in READ_TOOLS:
                assert text(await client.call_tool(tool, arguments)), tool
            said = json.loads(text(await client.call_tool("witness", {"file": "shop/doors.py", "line": line})))
            assert said["certified"]
            json.loads(text(await client.call_tool("counter_witness", {"file": "shop/doors.py", "line": line})))
            assert state(index) == before
            (root / "shop" / "doors.py").write_text(SHOP + "\n\ndef extra():\n    return greet('x')\n")
            await client.call_tool("save", {"changed": ["shop/doors.py"]})
            assert "shop.doors.extra" in text(await client.call_tool("search", {"name": "extra"}))
    anyio.run(session)
    assert state(index)[""] != before[""]


# -- a writer that commits while a reader reads -------------------------------------------------------------------------

def parsed(argv):
    args = cli.parser().parse_args(argv)
    args.view = cli.View(args)
    return args


def test_an_index_rewritten_while_a_command_reads_it_is_answered_again_from_a_whole_copy(tmp_path, capsys):
    root, index = make_repo(tmp_path)
    argv = ["calls", "unlock", "--index", str(index), "--json"]
    stale = answers(capsys, argv)[1]
    written = {}

    def writer_commits():
        (root / "shop" / "doors.py").write_text(SHOP.replace("    return Strong().check(token)\n\n\ndef enter",
                                                              "    return Strong().check(token) and greet(token)\n\n\ndef enter"))
        assert cli.main(["index", str(root), "--index", str(index)]) == 0
        written["state"] = state(index)

    runs = []

    def counted(args):
        runs.append(args.read_from_copy)
        return cli.cmd_calls(args)
    capsys.readouterr()
    code = cli._read_guarded(counted, parsed(argv), after_open=writer_commits)
    assert runs == [False, True]                           # the first reading was thrown away
    answer = capsys.readouterr().out
    fresh = answers(capsys, argv)[1]
    assert code == 0 and answer == fresh
    assert "shop.doors.greet" in fresh and answer != stale
    assert state(index) == written["state"]               # the reader wrote nothing after the writer finished


def test_a_command_over_an_index_that_holds_still_runs_once(tmp_path, capsys):
    root, index = make_repo(tmp_path)
    runs = []

    def counted(args):
        runs.append(args.read_from_copy)
        return cli.cmd_calls(args)
    capsys.readouterr()
    assert cli._read_guarded(counted, parsed(["calls", "unlock", "--index", str(index), "--json"])) == 0
    assert runs == [False] and capsys.readouterr().out.strip()


def test_a_database_error_on_the_direct_path_is_answered_again_from_a_copy(tmp_path, capsys):
    root, index = make_repo(tmp_path)
    argv = ["calls", "unlock", "--index", str(index), "--json"]
    expected = answers(capsys, argv)[1]
    runs = []

    def torn_once(args):
        runs.append(args.read_from_copy)
        if not args.read_from_copy:
            cli._open(args)
            index.touch()                      # a writer moved the file, and the reader met a page it could not read
            raise sqlite3.DatabaseError("database disk image is malformed")
        return cli.cmd_calls(args)
    capsys.readouterr()
    assert cli._read_guarded(torn_once, parsed(argv)) == 0
    assert runs == [False, True] and capsys.readouterr().out == expected


def test_a_database_error_on_an_index_nobody_wrote_is_not_hidden(tmp_path):
    root, index = make_repo(tmp_path)

    def damaged(args):
        cli._open(args)
        raise sqlite3.DatabaseError("database disk image is malformed")
    with pytest.raises(sqlite3.DatabaseError):
        cli._read_guarded(damaged, parsed(["calls", "unlock", "--index", str(index)]))


def test_a_copy_of_an_index_that_never_holds_still_is_refused(tmp_path):
    from contextcloud.store import IndexChanging
    root, index = make_repo(tmp_path)

    def copy_while_written():
        index.touch()
        os.utime(index, ns=(1, index.stat().st_mtime_ns + 1))
        return object()
    with pytest.raises(IndexChanging, match="try again"):
        Store._consistently(index, copy_while_written)


def test_a_command_says_so_and_exits_2_when_the_copy_never_holds_still(tmp_path, capsys):
    root, index = make_repo(tmp_path)
    older_schema(index)                          # forces the copy path
    original = Store._consistently

    def always_moving(path, copy):
        def moving():
            made = copy()
            os.utime(path, ns=(1, path.stat().st_mtime_ns + 1))
            return made
        return original(path, moving)
    Store._consistently = staticmethod(always_moving)
    try:
        code, out, err = answers(capsys, ["calls", "unlock", "--index", str(index), "--json"])
    finally:
        Store._consistently = staticmethod(original)
    assert code == 2 and out == "" and "being rewritten" in err and "try again" in err


def rewrite_doors(root, index):
    """Another process commits a new state of the index: doors.py now calls greet from unlock."""
    (root / "shop" / "doors.py").write_text(SHOP.replace("    return Strong().check(token)\n\n\ndef enter",
                                                          "    return Strong().check(token) and greet(token)\n\n\ndef enter"))
    assert cli.main(["index", str(root), "--index", str(index)]) == 0


def calls_greet(store) -> bool:
    return store.db.execute("SELECT 1 FROM edges WHERE kind = 'calls' AND tier = 'saved' AND target = 'shop.doors.greet'"
                            ).fetchone() is not None


def test_the_served_copy_made_while_a_writer_commits_is_made_again_whole(tmp_path, monkeypatch):
    """The MCP server's private copy is checked the way the commands' reads are: a writer that commits while the copy
    is read makes the copy start again, so the server answers from the index as it was after that commit, never a mix."""
    import shutil
    root, index = make_repo(tmp_path)
    real_copyfile = shutil.copyfile
    copies = []

    def copy_while_written(source, target, *args, **kwargs):
        made = real_copyfile(source, target, *args, **kwargs)
        if Path(source) == index:
            copies.append(target)
            if len(copies) == 1:
                rewrite_doors(root, index)        # the writer commits between the copy and the check after it
        return made
    monkeypatch.setattr(shutil, "copyfile", copy_while_written)
    store, signature = Store.private_copy(index, tmp_path)
    assert len(copies) == 2                               # the first copy was thrown away
    assert signature == Store.signature(index)
    assert calls_greet(store)
    store.close()


def test_the_server_copies_the_index_again_when_another_process_changes_it(tmp_path):
    from contextcloud.mcp_server import ServedIndex
    from contextcloud.syntax import Parser
    root, index = make_repo(tmp_path)
    served = ServedIndex(root, index, Parser(), build=False)
    first = served.store
    assert not calls_greet(first)
    rewrite_doors(root, index)
    written = state(index)
    second = served.store
    assert second is not first and calls_greet(second)
    assert served.writer is None                          # still only a reader
    assert state(index) == written                        # and the index is as the writer left it


def test_a_copy_of_an_index_that_never_holds_still_is_refused(tmp_path, monkeypatch):
    import shutil
    from contextcloud.store import IndexChanging
    root, index = make_repo(tmp_path)
    real_copyfile = shutil.copyfile

    def always_written(source, target, *args, **kwargs):
        made = real_copyfile(source, target, *args, **kwargs)
        if Path(source) == index:
            os.utime(index, ns=(index.stat().st_atime_ns, index.stat().st_mtime_ns + 1_000_000))
        return made
    monkeypatch.setattr(shutil, "copyfile", always_written)
    with pytest.raises(IndexChanging):
        Store.private_copy(index, tmp_path)
