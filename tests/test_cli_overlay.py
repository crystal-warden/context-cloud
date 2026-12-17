"""`contextcloud reaches --overlay PATH=FILE`: the answer `reaches` would give if the file read as proposed, from a read
only index that nothing is written to."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from contextcloud import cli

AUTH = "def check_token(t):\n    return t == 'x'\n"
API = "def handler(t):\n    return t\n"
API_CALLS = "from pkg.auth import check_token\n\n\ndef handler(t):\n    return check_token(t)\n"
THROUGH_QUIET = "def through(t):\n    return t\n"
THROUGH_ONE = "def through(t):\n    return 1\n"
BROKEN = "def handler(t:\n    return 1\n"
OTHER = "from pkg.auth import check_token\n\n\ndef through(t):\n    return check_token(t)\n"
BOOT = "from pkg.auth import check_token\n\ncheck_token('boot')\n"
API_IMPORTS_BOOT = "def handler(t):\n    import pkg.boot\n    return t\n"
WRAP = "from pkg import auth\n\n\ndef wrapped(t):\n    return auth.guard(t)\n"
AUTH_WITH_GUARD = AUTH + "\n\ndef guard(t):\n    return check_token(t)\n"
FRESH = "from pkg.auth import check_token\n\n\ndef fresh(t):\n    return check_token(t)\n"


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "auth.py").write_text(AUTH)
    (root / "pkg" / "api.py").write_text(API)
    (root / "pkg" / "other.py").write_text(OTHER)
    (root / "pkg" / "boot.py").write_text(BOOT)
    (root / "pkg" / "wrap.py").write_text(WRAP)
    index = tmp_path / "out" / "index.sqlite"
    assert cli.main(["index", str(root), "--index", str(index), "--no-color"]) == 0
    return root, index


def _reaches(capsys, index, function, *overlay, protected="pkg.auth.check_token"):
    argv = ["reaches", function, "--protected", protected, "--index", str(index), "--json", "--no-color"]
    for item in overlay:
        argv += ["--overlay", item]
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, (json.loads(out.out) if out.out.strip() else None), out.err


def _holder(tmp_path, text, name="proposed.txt"):
    path = tmp_path / name
    path.write_text(text)
    return path


def _fingerprint(index):
    return {suffix: (hashlib.sha256(Path(str(index) + suffix).read_bytes()).hexdigest() if Path(str(index) + suffix).exists() else None)
            for suffix in ("", "-wal", "-shm")}


def test_an_overlay_that_adds_a_call_into_a_protected_name_reaches_it(repo, tmp_path, capsys):
    root, index = repo
    assert _reaches(capsys, index, "pkg.api.handler")[1]["certainty"] == "no"
    code, answer, _ = _reaches(capsys, index, "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_CALLS)}")
    assert code == 0 and answer["certainty"] == "certain" and answer["to"] == "pkg.auth.check_token"
    assert (root / "pkg" / "api.py").read_text() == API


def test_an_overlay_can_name_a_function_the_index_does_not_hold(repo, tmp_path, capsys):
    added = API + "\n\ndef added(t):\n    from pkg.auth import check_token\n    return check_token(t)\n"
    code, answer, _ = _reaches(capsys, repo[1], "pkg.api.added", f"pkg/api.py={_holder(tmp_path, added)}")
    assert code == 0 and answer["certainty"] == "certain"


def test_an_overlay_that_removes_the_only_call_does_not_reach(repo, tmp_path, capsys):
    root, index = repo
    assert _reaches(capsys, index, "pkg.other.through")[1]["certainty"] == "certain"
    code, answer, _ = _reaches(capsys, index, "pkg.other.through", f"pkg/other.py={_holder(tmp_path, THROUGH_QUIET)}")
    assert code == 0 and answer["certainty"] == "no"


def test_an_overlay_answers_as_the_file_saved_would(repo, tmp_path, capsys):
    root, index = repo
    code, overlaid, _ = _reaches(capsys, index, "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_CALLS)}")
    (root / "pkg" / "api.py").write_text(API_CALLS)
    assert cli.main(["index", str(root), "--index", str(index), "--no-color"]) == 0
    capsys.readouterr()
    _, saved, _ = _reaches(capsys, index, "pkg.api.handler")
    for key in ("certainty", "to", "path", "reason", "witness"):
        assert overlaid[key] == saved[key], key


def test_a_second_overlay_file_is_read_together_with_the_first(repo, tmp_path, capsys):
    code, answer, _ = _reaches(capsys, repo[1], "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_CALLS, 'a.txt')}",
                               f"pkg/other.py={_holder(tmp_path, THROUGH_ONE, 'b.txt')}")
    assert code == 0 and answer["certainty"] == "certain"


@pytest.mark.parametrize("journal", [False, True])
def test_the_index_and_its_siblings_are_byte_identical_and_nothing_is_created_beside_it(repo, tmp_path, capsys, journal):
    root, index = repo
    if journal:
        import sqlite3
        db = sqlite3.connect(index)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('probe', '1')")
        db.commit()
        keep = db                       # held open: its -wal and -shm stay as they are
    before, listing = _fingerprint(index), sorted(os.listdir(index.parent))
    stamp = index.stat().st_mtime_ns
    code, answer, _ = _reaches(capsys, index, "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_CALLS)}")
    assert code == 0 and answer["certainty"] == "certain"
    assert _fingerprint(index) == before and sorted(os.listdir(index.parent)) == listing and index.stat().st_mtime_ns == stamp
    if journal:
        keep.close()


def test_a_read_only_index_in_a_read_only_directory_still_answers(repo, tmp_path, capsys):
    root, index = repo
    index.chmod(0o444)
    index.parent.chmod(0o555)
    try:
        code, answer, _ = _reaches(capsys, index, "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_CALLS)}")
    finally:
        index.parent.chmod(0o755)
    assert code == 0 and answer["certainty"] == "certain"


@pytest.mark.parametrize("make", ["no equals", "missing holder", "binary", "outside", "link", "not python", "empty path"])
def test_a_malformed_overlay_is_an_error_and_not_a_crash(repo, tmp_path, capsys, make):
    root, index = repo
    good = _holder(tmp_path, API_CALLS)
    binary = tmp_path / "bin.txt"
    binary.write_bytes(b"\xff\xfe\x00def f(:\n")
    (root / "pkg" / "lnk.py").symlink_to(root / "pkg" / "auth.py")
    item = {"no equals": "pkg/api.py", "missing holder": f"pkg/api.py={tmp_path / 'nope'}", "binary": f"pkg/api.py={binary}",
            "outside": f"../x.py={good}", "link": f"pkg/lnk.py={good}", "not python": f"pkg/api.txt={good}",
            "empty path": f"={good}"}[make]
    before = _fingerprint(index)
    code, answer, err = _reaches(capsys, index, "pkg.api.handler", item)
    assert code == 2 and answer is None and err.strip()
    assert "Traceback" not in err and _fingerprint(index) == before


def test_a_proposed_file_that_does_not_parse_is_read_as_far_as_it_goes_or_unknown(repo, tmp_path, capsys):
    code, answer, _ = _reaches(capsys, repo[1], "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, BROKEN)}")
    assert code in (0, 2)
    if code == 0:
        assert answer["certainty"] in ("no", "unknown", "likely", "certain")


def test_without_overlay_reaches_is_what_it_was(repo, capsys):
    code, answer, _ = _reaches(capsys, repo[1], "pkg.other.through")
    assert code == 0 and answer["certainty"] == "certain"


def test_an_overlay_that_adds_an_import_run_is_read_by_the_pass_that_reads_source(repo, tmp_path, capsys):
    # The import of a module that calls a protected function at its top level is not a call edge of the index: the
    # import run pass reads the text of the file for it, so only the shared reader can make the overlay change this.
    root, index = repo
    assert _reaches(capsys, index, "pkg.api.handler")[1]["certainty"] == "no"
    code, answer, _ = _reaches(capsys, index, "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_IMPORTS_BOOT)}")
    assert code == 0 and answer["certainty"] != "no"
    assert (root / "pkg" / "api.py").read_text() == API


def test_a_file_that_depends_on_an_overlaid_module_is_read_against_the_proposed_text(repo, tmp_path, capsys):
    # `pkg/wrap.py` is not overlaid and calls `auth.guard`, which the file on disk does not define.
    assert _reaches(capsys, repo[1], "pkg.wrap.wrapped")[1]["certainty"] != "certain"
    code, answer, _ = _reaches(capsys, repo[1], "pkg.wrap.wrapped", f"pkg/auth.py={_holder(tmp_path, AUTH_WITH_GUARD)}")
    assert code == 0 and answer["certainty"] == "certain" and answer["to"] == "pkg.auth.check_token"


def test_an_overlay_can_add_a_file_the_disk_does_not_hold(repo, tmp_path, capsys):
    root, index = repo
    code, answer, err = _reaches(capsys, index, "pkg.fresh.fresh", f"pkg/fresh.py={_holder(tmp_path, FRESH)}")
    assert code == 0 and answer["certainty"] == "certain", err
    assert not (root / "pkg" / "fresh.py").exists()


def test_nothing_stays_overlaid_after_the_command_returns(repo, tmp_path, capsys):
    from jedi.inference import InferenceState
    from parso import cache, file_io
    from contextcloud import sourcetext
    parse, stamp, save = InferenceState.parse_and_get_code, file_io.FileIO.get_last_modified, cache._save_to_file_system
    root, index = repo
    assert _reaches(capsys, index, "pkg.api.handler", f"pkg/api.py={_holder(tmp_path, API_CALLS)}")[0] == 0
    assert not sourcetext._held and sourcetext.held(root / "pkg" / "api.py") is None
    assert (InferenceState.parse_and_get_code, file_io.FileIO.get_last_modified, cache._save_to_file_system) == (parse, stamp, save)
    assert _reaches(capsys, index, "pkg.api.handler")[1]["certainty"] == "no"


def test_a_path_that_is_a_directory_in_the_repository_is_refused(repo, tmp_path, capsys):
    root, index = repo
    (root / "pkg" / "sub.py").mkdir()
    code, answer, err = _reaches(capsys, index, "pkg.api.handler", f"pkg/sub.py={_holder(tmp_path, API_CALLS)}")
    assert code == 2 and answer is None and "not a file" in err


def test_jedi_resolves_a_name_in_an_overlaid_module_that_the_disk_lacks(repo, tmp_path):
    from contextcloud import sourcetext
    from contextcloud.semantic import Resolver
    root = repo[0]
    wrap = (root / "pkg" / "wrap.py").read_text()
    line, column = 5, wrap.splitlines()[4].index("guard")

    def target():
        return Resolver(root, root / "pkg" / "wrap.py", wrap).value(line, column).target

    assert target() is None
    with sourcetext.overlaid(root, {"pkg/auth.py": AUTH_WITH_GUARD}):
        assert target() == "pkg.auth.guard"
    assert target() is None
