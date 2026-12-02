"""A3: the index reads the workspace's own code and nothing else.

It never follows a symbolic link or a path outside the root, skips `.venv`, `__pycache__`, `target`, hidden folders and
whatever a `.gitignore` in the workspace ignores, and passes over a file larger than the size cap with a note.
"""
import os
import sqlite3
import stat

import pytest

from contextcloud.indexer import Indexer
from contextcloud.journeyman import INDEX, index, where
from contextcloud.store import Store
from contextcloud.workspace import Refused, ignored, parse_gitignore


def indexed(root):
    db = sqlite3.connect(root / INDEX)
    try:
        return sorted(row[0] for row in db.execute("SELECT file FROM files WHERE tier = 'saved'"))
    finally:
        db.close()


def own(root):
    (root / "app.py").write_text("def main():\n    return 1\n")
    return root


# -- links and paths outside the root
def test_a_link_to_a_file_outside_the_root_is_not_read(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("def secret():\n    return 'key'\n")
    root = tmp_path / "ws"
    root.mkdir()
    own(root)
    os.symlink(outside / "secret.py", root / "secret.py")
    answer = index(root)
    assert indexed(root) == ["app.py"]
    assert answer["skipped"] == [{"file": "secret.py", "reason": "a link, which the map does not follow"}]
    assert where(root, "secret")["symbol"] is None


def test_a_linked_folder_is_not_walked(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "far.py").write_text("def far():\n    return 1\n")
    root = tmp_path / "ws"
    root.mkdir()
    own(root)
    (root / "pkg").mkdir()
    (root / "pkg" / "near.py").write_text("def near():\n    return 1\n")
    os.symlink(outside, root / "linked_out")
    os.symlink(root / "pkg", root / "linked_in")      # inside the root, still a link: no file is read twice
    index(root)
    assert indexed(root) == ["app.py", "pkg/near.py"]


def test_paths_that_leave_the_root_are_refused(tmp_path):
    (tmp_path / "x.py").write_text("def x():\n    return 1\n")
    root = tmp_path / "ws"
    root.mkdir()
    own(root)
    os.symlink(tmp_path, root / "up")
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store)
    indexer.index_all()
    result = indexer.sync_saved(["../x.py", str(tmp_path / "x.py"), "up/x.py"])
    assert result["changed"] == [] and sorted(result["refused"]) == sorted(["../x.py", str(tmp_path / "x.py"), "up/x.py"])
    for path in ("../x.py", str(tmp_path / "x.py"), "up/x.py"):
        with pytest.raises(Refused):
            indexer.set_working(path, "def x():\n    return 2\n")
    assert store.files("saved") == ["app.py"] and store.files("working") == []
    store.close()


def test_a_file_that_becomes_a_link_leaves_the_index(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    own(root)
    (root / "lib.py").write_text("def lib():\n    return 1\n")
    index(root)
    assert indexed(root) == ["app.py", "lib.py"]
    (tmp_path / "elsewhere.py").write_text("def lib():\n    return 2\n")
    (root / "lib.py").unlink()
    os.symlink(tmp_path / "elsewhere.py", root / "lib.py")
    index(root)
    assert indexed(root) == ["app.py"]


# -- folders that are not the code's own
def test_environments_caches_build_output_and_hidden_folders_index_nothing(tmp_path):
    root = own(tmp_path)
    for folder in (".venv/lib/python3.12/site-packages/dep", "venv/lib", "__pycache__", "pkg/__pycache__", "target/debug",
                   ".hidden", "node_modules/x"):
        (root / folder).mkdir(parents=True)
        (root / folder / "mod.py").write_text("def not_the_learners():\n    return 1\n")
    (root / ".dotfile.py").write_text("def hidden():\n    return 1\n")
    index(root)
    assert indexed(root) == ["app.py"]
    assert where(root, "not_the_learners")["symbol"] is None


# -- .gitignore
def test_gitignore_patterns():
    rules = parse_gitignore("\n".join([
        "# a comment", "", "build/", "*.gen.py", "!keep.gen.py", "/top_only.py", "docs/**/draft.py", "**/scratch",
        "notes/**", "data?.py", "[ab]x.py", "\\#hash.py", "trailing.py   "]))
    cases = {
        ("build", True): True, ("build", False): False, ("src/build", True): True,
        ("a.gen.py", False): True, ("deep/b.gen.py", False): True, ("keep.gen.py", False): False,
        ("top_only.py", False): True, ("sub/top_only.py", False): False,
        ("docs/draft.py", False): True, ("docs/a/b/draft.py", False): True, ("other/draft.py", False): False,
        ("scratch", True): True, ("x/y/scratch", True): True,
        ("notes/a.py", False): True, ("notes/x/y.py", False): True, ("notes", True): False,
        ("data1.py", False): True, ("data12.py", False): False,
        ("ax.py", False): True, ("cx.py", False): False, ("#hash.py", False): True, ("trailing.py", False): True,
        ("app.py", False): False,
    }
    for (path, is_dir), want in cases.items():
        assert ignored(rules, path, is_dir) is want, (path, is_dir)


def test_a_gitignore_in_a_folder_applies_below_it():
    rules = parse_gitignore("local.py\n/anchored.py\n", base="sub")
    assert ignored(rules, "sub/local.py", False) and ignored(rules, "sub/deeper/local.py", False)
    assert not ignored(rules, "local.py", False) and not ignored(rules, "other/local.py", False)
    assert ignored(rules, "sub/anchored.py", False) and not ignored(rules, "sub/deeper/anchored.py", False)


def test_what_the_workspace_gitignore_ignores_is_not_indexed(tmp_path):
    root = own(tmp_path)
    (root / ".gitignore").write_text("generated/\n*_pb2.py\n!keep_pb2.py\n")
    (root / "generated").mkdir()
    (root / "generated" / "out.py").write_text("def out():\n    return 1\n")
    (root / "msg_pb2.py").write_text("X = 1\n")
    (root / "keep_pb2.py").write_text("Y = 1\n")
    (root / "sub").mkdir()
    (root / "sub" / ".gitignore").write_text("local.py\n")
    (root / "sub" / "local.py").write_text("Z = 1\n")
    (root / "sub" / "kept.py").write_text("W = 1\n")
    (root / "local.py").write_text("V = 1\n")
    index(root)
    assert indexed(root) == ["app.py", "keep_pb2.py", "local.py", "sub/kept.py"]


def test_a_file_newly_ignored_leaves_the_index(tmp_path):
    root = own(tmp_path)
    (root / "draft.py").write_text("def draft():\n    return 1\n")
    index(root)
    assert indexed(root) == ["app.py", "draft.py"]
    (root / ".gitignore").write_text("draft.py\n")
    index(root)
    assert indexed(root) == ["app.py"]


# -- the size cap
BIG = "ROWS = [\n" + "    1,\n" * 80_000 + "]\n"     # 560 KB, over the 512 KB cap: data, not code anyone wrote


def test_a_file_over_the_size_cap_is_skipped_with_a_note(tmp_path):
    root = own(tmp_path)
    (root / "table.py").write_text(BIG)
    answer = index(root)
    assert indexed(root) == ["app.py"]
    assert answer["skipped"] == [{"file": "table.py", "reason": "546 KB, larger than the map reads (512 KB)"}]


def test_a_file_that_grows_past_the_cap_leaves_the_index(tmp_path):
    root = own(tmp_path)
    (root / "table.py").write_text("ROWS = [1]\n")
    index(root)
    assert indexed(root) == ["app.py", "table.py"]
    (root / "table.py").write_text(BIG)
    index(root)
    assert indexed(root) == ["app.py"]


def test_the_indexer_refuses_a_file_over_the_cap_it_is_asked_to_read(tmp_path):
    root = own(tmp_path)
    (root / "table.py").write_text(BIG)
    store = Store(tmp_path / "other.sqlite")
    result = Indexer(root, store).sync_saved(["app.py", "table.py"])
    assert result["changed"] == ["app.py"] and result["refused"] == ["table.py"]
    store.close()


# -- the index file
def test_the_index_file_is_its_owners_alone(tmp_path):
    index(own(tmp_path))
    assert stat.S_IMODE(os.stat(tmp_path / INDEX).st_mode) == 0o600
