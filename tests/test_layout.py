"""A Layout says where a project keeps its state and which of its files are tests, and the answers follow it."""
from contextcloud import answers
from contextcloud.layout import Layout, environment_paths, under

LOT = "class Lot:\n    pass\n\n\ndef disposition(item):\n    return item\n"


def make(root, layout=None, extra=None):
    files = {"lot.py": LOT, "other.py": "class Lot:\n    pass\n", "tests/__init__.py": "",
             "tests/test_lot.py": "from lot import disposition\n\n\ndef test_it():\n    disposition(1)\n    value = 2\n",
             **(extra or {})}
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text)
    answers.index(root, layout=layout or Layout())
    return root


def test_the_default_layout_keeps_state_in_contextcloud_and_calls_tests_tests(tmp_path):
    layout = Layout()
    assert str(layout.index_file).startswith(".contextcloud/") and str(layout.cache_dir) == ".contextcloud/cache"
    assert layout.is_test("tests/test_lot.py") and layout.is_test("pkg/test_x.py") and layout.is_test("pkg/x_test.py")
    assert layout.is_test("tests/helpers/anything.py")
    assert not layout.is_test("lot.py") and not layout.is_test("contests/x.py")


def test_an_index_made_with_the_default_layout_lands_in_the_state_folder(tmp_path):
    root = make(tmp_path)
    assert (root / answers.INDEX).exists()
    assert sorted(p.name for p in root.iterdir() if p.name.startswith(".")) == [".contextcloud"]
    assert (root / ".contextcloud" / "cache").is_dir()


def test_tests_are_answered_apart_and_sorted_last(tmp_path):
    root = make(tmp_path)
    answer = answers.where(root, "lot.disposition")
    assert [site["file"] for site in answer["testedBy"]] == ["tests/test_lot.py"] and answer["calledFrom"] == []
    (root / "tests" / "test_lot.py").write_text("class Lot:\n    pass\n")
    answers.index(root)
    assert [m["file"] for m in answers.where(root, "Lot")["matches"]] == ["lot.py", "other.py", "tests/test_lot.py"]


def test_a_tests_local_variables_are_not_definitions(tmp_path):
    root = make(tmp_path)
    assert answers.where(root, "value")["matches"] == [] and answers.where(root, "value")["symbol"] is None


def test_a_layout_can_name_another_test_root_and_folder(tmp_path):
    layout = Layout(state_dir=".host", index_name="map.sqlite", test_roots=("checks",), test_file_patterns=())
    root = make(tmp_path, layout, {"checks/check_lot.py": "from lot import disposition\n\n\ndef run():\n    disposition(3)\n"})
    assert (root / ".host" / "map.sqlite").exists()
    answer = answers.where(root, "lot.disposition", layout)
    assert sorted(site["file"] for site in answer["testedBy"]) == ["checks/check_lot.py"]
    assert [site["file"] for site in answer["calledFrom"]] == ["tests/test_lot.py"]


def test_skipped_paths_and_folders_are_left_out_of_the_index(tmp_path):
    layout = Layout(skip_paths=("tests/drafts",), skip_dirs=("archive",), skip_dir_prefixes=("scratch",))
    extra = {"tests/drafts/Lot_2.py": "class Lot:\n    pass\n", "archive/Lot_3.py": "class Lot:\n    pass\n",
             "scratch_one/Lot_4.py": "class Lot:\n    pass\n"}
    root = make(tmp_path, layout, extra)
    assert [m["file"] for m in answers.where(root, "Lot", layout)["matches"]] == ["lot.py", "other.py"]
    found = {m["file"] for m in answers.search(root, "Lot", layout)["matches"]}
    assert found <= {"lot.py", "other.py", "tests/test_lot.py"}
    default = answers.project_files(root)
    assert "archive/Lot_3.py" in default and "scratch_one/Lot_4.py" in default


def test_the_environment_adds_skipped_and_support_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTCLOUD_SKIP", " logs/ , night.py,")
    monkeypatch.setenv("CONTEXTCLOUD_SUPPORT_FILES", "standin.py")
    layout = Layout(skip_paths=("drafts",), support_paths=("kit",))
    assert layout.skipped_paths() == ("drafts", "logs", "night.py")
    assert layout.support_files() == ("kit", "standin.py")
    assert layout.skips_dir("logs") and layout.skips_dir("logs/deep") and layout.skips_file("night.py")
    assert not layout.skips_file("night.pyc.py")


def test_an_environment_variable_a_layout_names_is_the_one_read(monkeypatch):
    monkeypatch.setenv("HOST_SKIP", "a,b")
    monkeypatch.setenv("CONTEXTCLOUD_SKIP", "c")
    assert Layout(skip_environment="HOST_SKIP").skipped_paths() == ("a", "b")


def test_a_path_is_under_a_folder_only_on_a_whole_name():
    assert under("tests/test_x.py", ("tests",)) and under("tests", ("tests",))
    assert not under("tests_extra/x.py", ("tests",))
    assert environment_paths("NO_SUCH_VARIABLE_ANYWHERE") == ()


def test_the_certainty_words_come_from_the_layout(tmp_path):
    root = make(tmp_path)
    plain = answers.as_text("where", answers.where(root, "lot.disposition"))
    assert "(certain)" in plain
    words = {"semantic": "sure", "heuristic": "maybe", "unknown": "no idea"}
    custom = answers.as_text("where", answers.where(root, "lot.disposition"), Layout(certainty_words=words))
    assert "(sure)" in custom and "(certain)" not in custom
