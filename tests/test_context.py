"""Context packs: the budget's promise that whatever is cut is still named."""
import shutil
from pathlib import Path

from contextcloud.context import ContextBuilder
from contextcloud.indexer import Indexer
from contextcloud.store import Store

DATA = Path(__file__).parent / "data" / "context"


def test_a_tight_budget_keeps_the_focus_and_names_what_it_cut(tmp_path):
    shutil.copytree(DATA / "cross_file_call" / "repo", tmp_path / "repo")
    store = Store(tmp_path / "index.sqlite")
    Indexer(tmp_path / "repo", store).index_all()
    store.close()
    builder = ContextBuilder(tmp_path / "index.sqlite", tmp_path / "repo")
    focus = builder.resolve_focus("checkout", "saved")[0][0]
    full = builder.pack(focus, 10 ** 6)
    tight = builder.pack(focus, 1)
    assert [i.role for i in tight.items] == ["focus"]
    assert len(tight.omitted) == len(full.items) - 1
    builder.close()
