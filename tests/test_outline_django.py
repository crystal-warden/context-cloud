"""`contextcloud outline` on Django shaped code: migrations folded into one line, model fields under their class, and a
layout that fits the terminal.

The case under `tests/outline_case/` is a small notebook site written for these tests, a project package and one package
of models, views, forms, admin and three migrations. It is indexed without Django installed, so everything here comes from
the text of the files.
"""
import json
import shutil
from pathlib import Path

import pytest

from contextcloud import cli

CASE = Path(__file__).resolve().parent / "outline_case"


def build(root, index):
    assert cli.main(["index", str(root), "--index", str(index)]) == 0


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    root = tmp_path_factory.mktemp("outline_site") / "ws"
    shutil.copytree(CASE, root)
    (root / "journal" / "migrations" / "helpers.py").write_text("class Migration:\n    pass\n")
    index = root.parent / "index.sqlite"
    build(root, index)
    return root, index


def run(capsys, index, *argv, columns=None, monkeypatch=None):
    if monkeypatch is not None and columns is not None:
        monkeypatch.setenv("COLUMNS", str(columns))
    code = cli.main(["outline", *argv, "--index", str(index)])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return captured.out


def as_json(capsys, index, *argv):
    return json.loads(run(capsys, index, *argv, "--json"))


def test_migrations_fold_into_one_summary_line(case, capsys):
    _, index = case
    out = run(capsys, index, "journal")
    assert "0001_initial" not in out and "migrations.0" not in out
    assert "migrations folded: 3 migrations, newest 0003_note_pinned, 11 symbols (--migrations lists them)" in out
    # the folded modules leave the submodule list and the count too
    assert "(package, 24 symbols)" in out and "migrations.0" not in out
    # a module in the folder that is not a Django migration stays in the listing
    assert "migrations.helpers.Migration" in out


def test_the_migrations_flag_lists_every_migration(case, capsys):
    _, index = case
    out = run(capsys, index, "journal", "--migrations", "--all")
    assert "migrations folded" not in out
    for name in ("0001_initial.Migration", "0002_note.Migration", "0003_note_pinned.keep_going"):
        assert name in out


def test_the_migrations_package_and_a_migration_file_show_in_full(case, capsys):
    _, index = case
    out = run(capsys, index, "journal.migrations")
    assert "0003_note_pinned.keep_going" in out and "folded" not in out
    out = run(capsys, index, "journal/migrations/0002_note.py")
    assert "Migration.operations" in out and "folded" not in out


def test_json_keeps_every_migration_row_and_marks_it(case, capsys):
    _, index = case
    said = as_json(capsys, index, "journal", "--all")
    marked = [s for s in said["symbols"] if s.get("migration")]
    assert len(marked) == 11 and all("/migrations/00" in s["file"] for s in marked)
    assert not any(s.get("migration") for s in said["symbols"] if s["file"] == "journal/models.py")
    assert said["migrations"] == [{"package": "journal.migrations", "modules": 3, "newest": "0003_note_pinned", "symbols": 11}]
    assert said["migrations_folded"] is False and said["count"] == 35
    helper = next(s for s in said["symbols"] if s["name"] == "journal.migrations.helpers.Migration")
    assert "migration" not in helper


def test_a_migrations_folder_is_folded_by_name_when_its_text_cannot_be_read(case, capsys, tmp_path):
    root, _ = case
    copy = tmp_path / "ws"
    shutil.copytree(root, copy)
    (copy / "journal" / "migrations" / "helpers.py").unlink()
    index = tmp_path / "index.sqlite"
    build(copy, index)
    capsys.readouterr()
    shutil.rmtree(copy / "journal" / "migrations")
    (copy / "journal" / "models.py").unlink()
    out = run(capsys, index, "journal")
    assert "migrations folded: 3 migrations, newest 0003_note_pinned" in out
    # the model fields come from the text, which is gone, so the classes stay plain
    assert "CharField" not in out and "models.Note " in out


def test_model_fields_show_their_type_under_the_class(case, capsys):
    _, index = case
    out = run(capsys, index, "journal.models")
    rows = {line.split()[0]: line.split() for line in out.splitlines() if line.startswith("  ")}
    assert rows["models.Note"][1] == "model"
    text = "\n".join(" ".join(line.split()) for line in out.splitlines())
    assert "Notebook.title CharField models.py:5" in text
    assert "Notebook.owner ForeignKey to auth.User models.py:7" in text
    assert "Note.notebook ForeignKey to Notebook models.py:14" in text
    assert "Note.body TextField models.py:15" in text
    assert "Note.labels ManyToManyField to Label models.py:16" in text
    # an attribute that is not a field call, a method and a plain class keep their kind
    assert "Note.shortcut variable" in text and "Note.preview method" in text and "Note.Meta class" in text
    assert "PlainHelper class" in text and "PlainHelper.colour variable" in text


def test_json_marks_models_and_fields(case, capsys):
    _, index = case
    said = as_json(capsys, index, "journal.models")
    by_name = {s["name"]: s for s in said["symbols"]}
    assert by_name["journal.models.Note"]["model"] is True
    assert by_name["journal.models.Note.notebook"]["field"] == {"type": "ForeignKey", "to": "Notebook"}
    assert by_name["journal.models.Note.body"]["field"] == {"type": "TextField", "to": None}
    assert by_name["journal.models.Notebook.owner"]["field"] == {"type": "ForeignKey", "to": "auth.User"}
    for plain in ("journal.models.Note.shortcut", "journal.models.PlainHelper", "journal.models.PlainHelper.colour",
                  "journal.models.Note.Meta.ordering", "journal.models.Note.preview"):
        assert "model" not in by_name[plain] and "field" not in by_name[plain]


def test_a_model_inheriting_from_a_model_of_another_module_is_a_model(tmp_path, capsys):
    root = tmp_path / "ws"
    (root / "shared").mkdir(parents=True)
    (root / "shared" / "__init__.py").write_text("")
    (root / "shared" / "base.py").write_text(
        "from django.db import models\n\n\nclass Stamped(models.Model):\n    made = models.DateTimeField()\n")
    (root / "shared" / "things.py").write_text(
        "from django.db.models import CharField\n\nfrom shared.base import Stamped\n\n\n"
        "class Thing(Stamped):\n    label = CharField(max_length=5)\n\n\nclass Other(object):\n    label = CharField()\n")
    index = tmp_path / "index.sqlite"
    build(root, index)
    capsys.readouterr()
    said = as_json(capsys, index, "shared.things")
    by_name = {s["name"]: s for s in said["symbols"]}
    assert by_name["shared.things.Thing"]["model"] is True
    assert by_name["shared.things.Thing.label"]["field"] == {"type": "CharField", "to": None}
    assert "model" not in by_name["shared.things.Other"] and "field" not in by_name["shared.things.Other.label"]


@pytest.mark.parametrize("columns", [40, 60, 80])
def test_lines_fit_the_terminal_and_cut_cells_with_an_ellipsis(case, capsys, monkeypatch, columns):
    _, index = case
    out = run(capsys, index, "journal.models", columns=columns, monkeypatch=monkeypatch)
    table = [line for line in out.splitlines() if line.startswith("  ")]
    assert table and all(len(line) <= columns for line in table)
    # every row still ends in its place, so no cell broke across lines
    assert all(line.rsplit(" ", 1)[-1].rsplit(":", 1)[-1].isdigit() or "…" in line.rsplit(" ", 1)[-1] for line in table)
    if columns == 40:
        assert any("…" in line for line in table)


def test_a_wide_terminal_cuts_nothing(case, capsys, monkeypatch):
    _, index = case
    out = run(capsys, index, "journal.models", columns=200, monkeypatch=monkeypatch)
    assert "…" not in out and "ManyToManyField to Label" in out
