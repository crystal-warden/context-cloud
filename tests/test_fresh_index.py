"""Suggestion 9: an answer from a fresh index without reading the whole workspace again.

When no file changed, `where` answers from the index as it is (Jedi is not loaded). When files changed, what is read
again is those files and the files whose facts follow from them, never the rest; A4 (test_incremental_equals_full)
checks that this loses nothing.
"""
import os
import subprocess
import sys
from pathlib import Path

from contextcloud.indexer import Indexer
from contextcloud.journeyman import INDEX, index, where
from contextcloud.store import Store

PACKAGE = str(Path(__file__).resolve().parents[1])


def make(root):
    (root / "core.py").write_text("def helper(x):\n    return str(x)\n")
    (root / "util.py").write_text("from core import helper\n\n\ndef use():\n    return helper(2)\n")
    (root / "app.py").write_text("import util\n\n\ndef main():\n    return util.use().upper()\n")
    (root / "alone.py").write_text("def lonely():\n    return 1\n")
    return root


def test_no_change_answers_without_loading_jedi(tmp_path):
    root = make(tmp_path)
    index(root)
    script = ("import sys\nfrom pathlib import Path\nfrom contextcloud.journeyman import index, where\n"
              "answer = index(Path.cwd())\nprint(answer['changed'], 'jedi' in sys.modules, where(Path.cwd(), 'helper')['symbol'])\n")
    out = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True, text=True,
                         env=dict(os.environ, PYTHONPATH=PACKAGE), check=True)
    assert out.stdout.split() == ["0", "False", "core.helper"]


def sync(root, changed):
    store = Store(root / INDEX)
    try:
        return Indexer(root, store).sync_saved(changed)
    finally:
        store.close()


def test_a_change_reads_again_the_files_that_reach_it_and_no_others(tmp_path):
    root = make(tmp_path)
    index(root)
    (root / "core.py").write_text("def helper(x):\n    return [x]\n")
    result = sync(root, ["core.py"])
    # app.py never names core, but what it calls .upper() on is what core.helper returns
    assert result["reindexed_dependents"] == ["app.py", "util.py"]
    assert where(root, "builtins.str.upper")["calledFrom"] == []


def test_a_comment_only_change_reads_that_file_alone(tmp_path):
    root = make(tmp_path)
    index(root)
    (root / "core.py").write_text("# helpers\n\ndef helper(x):\n    return str(x)  # text\n")
    assert sync(root, ["core.py"])["reindexed_dependents"] == []
    assert where(root, "core.helper")["defined"] == [{"file": "core.py", "line": 3, "name": "function"}]


def test_a_leaf_file_reads_nothing_else(tmp_path):
    root = make(tmp_path)
    index(root)
    (root / "alone.py").write_text("def lonely():\n    return 2\n")
    assert sync(root, ["alone.py"])["reindexed_dependents"] == []
