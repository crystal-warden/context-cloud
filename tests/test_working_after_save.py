"""A buffer that persists across a later save is re-resolved in the working view against the files as now saved
when it reaches a changed module, and left alone when it does not."""
import shutil
from pathlib import Path

from contextcloud.indexer import Indexer
from contextcloud.store import Store

HERE = Path(__file__).parent


def test_a_save_the_buffer_does_not_reach_leaves_it_alone(tmp_path):
    shutil.copytree(HERE / "working_reach_case" / "repo", tmp_path / "repo")
    (tmp_path / "repo" / "other.py").write_text("def lone():\n    return 1\n")
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(tmp_path / "repo", store)
    indexer.index_all()
    indexer.set_working("app.py", "import util\n\n\ndef main():\n    return util.use().get()\n")
    (tmp_path / "repo" / "other.py").write_text("def lone():\n    return 2\n")
    assert indexer.sync_saved(["other.py"])["reresolved_buffers"] == []
    (tmp_path / "repo" / "core.py").write_text("def helper():\n    return 3\n")
    assert indexer.sync_saved(["core.py"])["reresolved_buffers"] == ["app.py"]
    store.close()


def test_working_view_reflects_deleted_target_after_save(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "lib.py").write_text("def helper():\n    return 1\n")
    (root / "app.py").write_text("from lib import helper\n\n\ndef run():\n    return helper()\n")
    store = Store(tmp_path / "index.sqlite")
    indexer = Indexer(root, store)
    indexer.index_all()
    indexer.set_working("app.py", "from lib import helper\n\n\ndef run():\n    return helper() + 1\n")
    before = store.db.execute(
        "SELECT target, resolution FROM working_edges WHERE file = 'app.py' AND kind = 'calls' AND name = 'helper'"
    ).fetchone()
    assert before == ("lib.helper", "semantic")
    (root / "lib.py").write_text("def renamed():\n    return 1\n")
    report = indexer.sync_saved(["lib.py"])
    assert "app.py" in report["reresolved_buffers"]
    after = store.db.execute(
        "SELECT target, resolution FROM working_edges WHERE file = 'app.py' AND kind = 'calls' AND name = 'helper'"
    ).fetchone()
    assert after == (None, "unknown")
    store.close()
