"""The format tables and links (format contracts S3): rows read only while their file is unchanged, inferred signs
that point at real lines, declarations that resolve or say why not, and a C listing kept apart from the Python one."""
import shutil
import sqlite3
from pathlib import Path

from contextcloud import workspace
from contextcloud.formats import record, store
from contextcloud.store import Store

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "fixtures" / "formats"


def recorded(tmp_path, case="E1a", declared=False):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / case / "repo", repo)
    if declared:
        shutil.copy(CASES / "E1c" / "formats.toml", repo / "formats.toml")
    db = sqlite3.connect(tmp_path / "index.sqlite")
    return repo, db, record.record(repo, db, None, CASES / case / "ast")


def find(links, a, b):
    got = [l for l in links if {f"{l['a']['file']}:{l['a']['line']}", f"{l['b']['file']}:{l['b']['line']}"} == {a, b}]
    return got


def test_an_index_gets_the_format_tables(tmp_path):
    s = Store(tmp_path / "index.sqlite")
    tables = {r[0] for r in s.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"format_sites", "format_fields", "format_links", "format_depends", "format_declarations"} <= tables
    s.close()


def test_the_inferred_link_carries_five_signs_each_on_a_line_that_holds_it(tmp_path):
    repo, _, got = recorded(tmp_path)
    links = find(got["links"], "prismpath-ebpf/gnet/gn_batch.c:190", "integrations/governed_net/xdp_userspace.py:70")
    assert len(links) == 1
    link = links[0]
    assert link["origin"] == "inferred" and link["certainty"] == "candidate"
    signs = {s["sign"]: s for s in link["signs"]}
    assert list(signs) == ["arity", "conversions", "names", "source", "invocation"]
    lines = lambda f: (repo / f).read_text().split("\n")
    assert "outcome" in lines(signs["names"]["file"])[signs["names"]["line"] - 1]
    assert "src_ip" in lines(signs["names"]["file"])[signs["names"]["end_line"] - 1]
    assert '"gn_batch.c"' in lines(signs["source"]["file"])[signs["source"]["line"] - 1]
    assert 'subprocess.run(["cc"' in lines(signs["invocation"]["file"])[signs["invocation"]["line"] - 1]
    pair = find(got["links"], "prismpath-ebpf/gnet/gn_loader.c:145", "prismpath-ebpf/gnet/gn_batch.c:190")[0]
    named = next(s for s in pair["signs"] if s["sign"] == "names_other")
    assert "gn_batch" in lines(named["file"])[named["line"] - 1]
    alone = find(got["links"], "prismpath-ebpf/gnet/gn_loader.c:145", "integrations/governed_net/xdp_userspace.py:70")
    assert alone[0]["certainty"] == "unknown" and [s["sign"] for s in alone[0]["signs"]] == ["arity", "conversions"]


def test_a_declaration_confirms_the_link_while_its_sites_resolve(tmp_path):
    _, _, got = recorded(tmp_path, declared=True)
    declared = [l for l in got["links"] if l["origin"] == "declared"]
    assert len(declared) == 3 and all(l["certainty"] == "confirmed" for l in declared)
    assert all(d["status"] == "resolved" for d in got["declarations"])


def test_a_renamed_function_makes_the_declared_link_unknown(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / "E1a" / "repo", repo)
    shutil.copy(CASES / "E1c" / "formats.toml", repo / "formats.toml")
    py = repo / "integrations" / "governed_net" / "xdp_userspace.py"
    py.write_text(py.read_text().replace("def _parse(", "def _parse_line(").replace("_parse(line", "_parse_line(line"))
    got = record.record(repo, sqlite3.connect(tmp_path / "index.sqlite"), None, CASES / "E1a" / "ast")
    declared = [l for l in got["links"] if l["origin"] == "declared"]
    consumer = [d for d in got["declarations"] if d["role"] == "consumer"][0]
    assert consumer["status"] == "not found" and "declared site not found" in consumer["reason"]
    assert declared and all(l["certainty"] == "unknown" and "declared site not found" in l["reason"] for l in declared)


def test_a_file_edited_after_recording_is_not_read(tmp_path):
    repo, db, got = recorded(tmp_path)
    before = {s["file"] for s in store.read_sites(db, repo)[0]}
    assert "integrations/governed_net/xdp_userspace.py" in before
    path = repo / "integrations" / "governed_net" / "xdp_userspace.py"
    path.write_text(path.read_text() + "\n# edited\n")
    sites, stale = store.read_sites(db, repo)
    assert stale == ["integrations/governed_net/xdp_userspace.py"]
    assert "integrations/governed_net/xdp_userspace.py" not in {s["file"] for s in sites}
    assert not [d for d in store.read_depends(db, repo) if d["file"].endswith("xdp_userspace.py")]


def test_c_files_are_listed_apart_with_the_same_ignore_rules(tmp_path):
    (tmp_path / "a.c").write_text("")
    (tmp_path / "b.h").write_text("")
    (tmp_path / "c.py").write_text("")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "d.c").write_text("")
    (tmp_path / ".gitignore").write_text("build/\n")
    assert workspace.c_files(tmp_path)[0] == ["a.c", "b.h"]
    assert workspace.python_files(tmp_path)[0] == ["c.py"]
