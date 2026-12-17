"""`contextcloud why` reads the answers the last certification stored, from the index itself, when they are current, and
certifies a copy in memory only when they are not. Either way it gives the same answer, and the index is never written."""
import hashlib
import io
import json
import sqlite3
from contextlib import redirect_stdout

import pytest

from contextcloud import cli, incremental
from contextcloud.store import Store, certify

BILLING = "def charge(total):\n    return total\n\n\ndef refund(total):\n    return total\n\n\nrefund = charge\n"
LEDGER = ("class Ledger:\n    def apply(self, n):\n        return n\n\n    def run(self, n):\n        return self.apply(n)\n\n\n"
          "class Sub(Ledger):\n    def apply(self, n):\n        return n + 1\n")
PATCHED = "import billing\n\n\ndef settle(total):\n    return total\n\n\nbilling.settle = settle\n"
MAIN = ("import billing\nimport ledger\nimport patched\n\n\ndef pay(total):\n    return billing.charge(total)\n\n\n"
        "def post(obj: ledger.Ledger, n):\n    return obj.apply(n)\n\n\ndef again(total):\n    return billing.refund(total)\n\n\n"
        "def settle(total):\n    return billing.settle(total)\n\n\ndef built(n):\n    return ledger.Sub().run(n)\n\n\n"
        "def shout(text):\n    return text.upper()\n")
FILES = {"billing.py": BILLING, "ledger.py": LEDGER, "patched.py": PATCHED, "main.py": MAIN}


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


def make_index(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in FILES.items():
        (repo / name).write_text(text)
    index = tmp_path / "kept" / "index.sqlite"
    assert cli.main(["index", str(repo), "--index", str(index)]) == 0
    return index


def call_sites(index):
    db = sqlite3.connect(f"file:{index}?immutable=1", uri=True)
    return [f"{file}:{line}:{col}" for file, line, col in
            db.execute("SELECT file, line, col FROM edges WHERE tier = 'saved' AND kind = 'calls' ORDER BY file, line, col")]


def why(index, place):
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["why", place, "--index", str(index), "--json"])
    return code, out.getvalue()


def digest(index):
    return hashlib.sha256(index.read_bytes()).hexdigest()


def forget_stamp(index):
    """The index as an older version left it: certified, with no stamp."""
    db = sqlite3.connect(index)
    db.execute("DELETE FROM meta WHERE key LIKE 'certified:%'")
    db.commit()
    db.close()


def test_every_call_site_answers_as_the_copy_that_certifies_did(tmp_path, monkeypatch):
    stamped = make_index(tmp_path)
    older = tmp_path / "older.sqlite"
    older.write_bytes(stamped.read_bytes())
    forget_stamp(older)                         # no stamp: why certifies a copy, which is what it always did
    sites = call_sites(stamped)
    assert len(sites) >= 8
    expected = {site: why(older, site) for site in sites}
    kinds = {json.loads(out)["certainty"] for _, out in expected.values()}
    assert {"certain", "unknown"} <= kinds
    before = digest(stamped)

    def never_copy(path):
        raise AssertionError("a current index is read directly, not copied and certified")
    monkeypatch.setattr(Store, "overlay_copy", never_copy)
    for site in sites:
        assert why(stamped, site) == expected[site], site
    assert digest(stamped) == before


def test_an_index_without_a_current_stamp_is_certified_on_a_copy(tmp_path, monkeypatch):
    index = make_index(tmp_path)
    site = call_sites(index)[0]
    forget_stamp(index)
    before, copies = digest(index), []
    original = Store.overlay_copy.__func__
    monkeypatch.setattr(Store, "overlay_copy", classmethod(lambda cls, path: copies.append(path) or original(cls, path)))
    why(index, site)
    assert copies == [index]
    assert digest(index) == before


def test_a_stamp_for_other_files_or_other_code_is_not_current(tmp_path, monkeypatch):
    index = make_index(tmp_path)
    store = Store.read_only(index)
    assert incremental.holds_stored(store.db, "saved")
    store.close()
    db = sqlite3.connect(index)
    db.execute("UPDATE files SET sha256 = 'moved' WHERE file = 'main.py' AND tier = 'saved'")
    db.commit()
    db.close()
    store = Store.read_only(index)
    assert not incremental.holds_stored(store.db, "saved")
    store.close()
    monkeypatch.setattr(incremental, "_code_digest", "another version of the code")
    (tmp_path / "second").mkdir()
    other = make_index(tmp_path / "second")
    monkeypatch.setattr(incremental, "_code_digest", None)
    store = Store.read_only(other)
    assert not incremental.holds_stored(store.db, "saved")      # certified by other code than the code that asks
    store.close()


def test_certifying_an_indexed_repository_again_changes_nothing(tmp_path):
    """The reason a stored answer may stand for a certification: `contextcloud index` ends in the same answers the
    certification of the finished index gives."""
    index = make_index(tmp_path)

    def rows(path):
        db = sqlite3.connect(f"file:{path}?immutable=1", uri=True)
        return {table: sorted(repr(row) for row in db.execute(f"SELECT * FROM {table}"))
                for table in ("edges", "framework_entries", "symbols")}
    stored = rows(index)
    again = tmp_path / "again.sqlite"
    again.write_bytes(index.read_bytes())
    store = Store(again)
    certify(store.db, "saved")
    store.db.commit()
    store.close()
    assert rows(again) == stored
