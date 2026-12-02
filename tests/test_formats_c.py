"""The C producer extractor (format contracts S1): the incident's two printf lines read from clang's JSON, the loop and
parse failure cases, and a trimmed recording giving the same rows as the full dump."""
import shutil
from pathlib import Path

import pytest

from contextcloud.formats import c_emits, clang_ast

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "fixtures" / "formats"
CLANG = clang_ast.find_clang()
needs_clang = pytest.mark.skipif(CLANG is None, reason="clang is not on this machine")
GN_NAMES = "outcome reason edge cause emitted request_id cmd hclass arg0 arg1 name_len data_len handle image_index " \
           "src_port src_ip".split()


def c_files(repo):
    return sorted(str(p.relative_to(repo)) for p in repo.rglob("*") if p.suffix in (".c", ".h"))


def rows_of(case, clang=None):
    repo = CASES / case / "repo"
    rows, _ = c_emits.scan(repo, c_files(repo), clang, None if clang else CASES / case / "ast")
    return rows


def site(rows, file, line):
    found = [r for r in rows if r["file"].endswith(file) and r["line"] == line]
    assert len(found) == 1, (file, line, [(r["file"], r["line"]) for r in rows])
    return found[0]


def test_the_two_producers_before_the_fix():
    rows = rows_of("E1a")
    loader, batch = site(rows, "gn_loader.c", 145), site(rows, "gn_batch.c", 190)
    for row in (loader, batch):
        assert row["certainty"] == "confirmed" and row["fixed_arity"] and row["arity"] == 16
        assert [f["position"] for f in row["fields"]] == list(range(1, 17))
        assert row["fields"][5]["width_class"] == "ll" and row["fields"][2]["type_class"] == "signed"
        assert row["version"].startswith("Ubuntu clang version 18")
    assert (loader["function"], batch["function"]) == ("test_run", "main")
    col3 = loader["fields"][2]
    assert col3["shape"] == "conditional_literal" and col3["literal"] == "-1"
    assert col3["condition_column"] == 5 and col3["sentinel_when"] == "zero" and col3["value_text"] == "ev.edge"
    assert batch["fields"][2]["shape"] == "field" and batch["fields"][2]["text"] == "out->edge"
    assert batch["fields"][4]["text"] == "ring_used" and batch["fields"][2]["qual_type"] == "const __s32"
    assert batch["flags_source"] == "build line"


def test_after_the_fix_both_print_the_sentinel_on_column_five():
    batch = site(rows_of("E1b"), "gn_batch.c", 191)
    col3 = batch["fields"][2]
    assert col3["shape"] == "conditional_literal" and col3["condition_column"] == 5 and col3["literal"] == "-1"
    assert col3["condition_subject"] == "ring_used" and col3["sentinel_when"] == "zero"


def test_the_counters_line_has_a_leading_word():
    row = site(rows_of("E1a"), "gn_batch.c", 200)
    assert row["fixed_arity"] and row["arity"] == 5 and row["leading"] == "counters" and row["stream"] == "stderr"
    assert [f["position"] for f in row["fields"]] == [2, 3, 4, 5]


def test_a_hex_byte_loop_is_part_of_a_line():
    row = site(rows_of("E1a"), "gn_loader.c", 160)
    assert row["certainty"] == "candidate" and not row["fixed_arity"] and "in a loop" in row["reason"]


def test_every_call_has_a_row_and_readers_claim_nothing():
    rows = rows_of("E1a")
    for file in ("gn_batch.c", "gn_loader.c"):
        text = (CASES / "E1a" / "repo" / "prismpath-ebpf" / "gnet" / file).read_text()
        assert len([r for r in rows if r["file"].endswith(file)]) == len(c_emits.lexical_sites(text))
    readers = [r for r in rows if r["role"] == "reads"]
    assert len(readers) == 2 and all(r["certainty"] == "unknown" and "no claim" in r["reason"] for r in readers)


def test_without_clang_or_a_recording_every_site_is_unknown(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / "E1a" / "repo", repo)
    rows, _ = c_emits.scan(repo, c_files(repo), None, None)
    assert rows and all(r["certainty"] == "unknown" and r["reason"] == "not parsed: no clang" for r in rows)


def test_a_recording_of_other_text_is_not_read(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(CASES / "E1a" / "repo", repo)
    path = repo / "prismpath-ebpf" / "gnet" / "gn_batch.c"
    path.write_text(path.read_text() + "\n/* edited */\n")
    rows, metas = c_emits.scan(repo, c_files(repo), None, CASES / "E1a" / "ast")
    assert metas["prismpath-ebpf/gnet/gn_batch.c"]["stale"]
    assert all(r["certainty"] == "unknown" for r in rows if r["file"].endswith("gn_batch.c"))


def test_the_literal_grammar():
    assert c_emits.decode_literal('"a\\tb %u\\n"') == "a\tb %u\n"
    assert c_emits.decode_literal('"a \\342\\200\\224 b\\n"') == "a \u2014 b\n"           # clang's escapes are UTF-8 bytes
    convs = c_emits.conversions("%-*.*f %%d %02x %llu %zu")
    assert [c["text"] for c in convs] == ["%-*.*f", "%02x", "%llu", "%zu"] and convs[0]["takes"] == 3
    assert c_emits.not_understood("%u %y") == ["%y"]
    assert c_emits.tokens_of("m %d;%u\n", c_emits.conversions("m %d;%u\n"))[0] is False


@needs_clang
def test_the_live_dump_gives_the_recorded_rows():
    for case in ("E1a", "E1b"):
        live = [{k: v for k, v in r.items() if k != "version"} for r in rows_of(case, CLANG)]
        recorded = [{k: v for k, v in r.items() if k != "version"} for r in rows_of(case)]
        assert live == recorded, case


@needs_clang
def test_a_trimmed_recording_gives_the_rows_of_the_whole_dump(tmp_path):
    repo = CASES / "E1a" / "repo"
    for rel in ("prismpath-ebpf/gnet/gn_batch.c", "prismpath-ebpf/gnet/gn_loader.c"):
        whole = clang_ast.parse(repo, rel, CLANG)
        full_rows = c_emits.from_dump(repo, whole["ast"], whole["meta"])
        path = clang_ast.record(repo, rel, tmp_path, CLANG)
        data = clang_ast.load_record(path)
        assert c_emits.from_dump(repo, data["ast"], data["meta"]) == full_rows
        assert path.stat().st_size < 100_000 < whole["meta"]["bytes"]


@needs_clang
def test_a_missing_header_makes_every_site_unknown_with_clangs_error(tmp_path):
    (tmp_path / "broken.c").write_text('#include <stdio.h>\n#include "nowhere.h"\n'
                                       'int main(void) { printf("%u %u %u %u\\n", 1u, 2u, 3u, 4u); return 0; }\n')
    rows, metas = c_emits.scan(tmp_path, ["broken.c"], CLANG, None)
    assert metas["broken.c"]["errors"] >= 1
    assert len(rows) == 1 and rows[0]["certainty"] == "unknown"
    assert "nowhere.h" in rows[0]["reason"] and "did not parse" in rows[0]["reason"]


@needs_clang
def test_loops_macros_and_inactive_branches(tmp_path):
    (tmp_path / "shapes.c").write_text(
        "#include <stdio.h>\n"
        "#define SAY(x) printf(\"%d %d %d %d\\n\", (x), 0, 0, 0)\n"
        "int main(int argc, char **argv) {\n"
        "    for (int i = 0; i < argc; i++) printf(\"m %d %u;\", i, (unsigned)i);\n"
        "    printf(\"\\n\");\n"
        "    SAY(argc);\n"
        "    printf(\"%u %u %u %d\\n\", 1u, 2u, 3u, argc > 1 ? -1 : argc);\n"
        "#if 0\n"
        "    printf(\"%u\\n\", 7u);\n"
        "#endif\n"
        "    fprintf(stderr, \"usage: %s\\n\", argv[0]);\n"
        "    return 0;\n"
        "}\n"
        "#define UNUSED() printf(\"%d\\n\", 1)\n")
    rows, _ = c_emits.scan(tmp_path, ["shapes.c"], CLANG, None)
    by_line = {}
    for row in rows:
        by_line.setdefault(row["line"], []).append(row)
    assert by_line[4][0]["certainty"] == "candidate" and "in a loop" in by_line[4][0]["reason"]
    assert by_line[5][0]["kind"] == "text"
    assert by_line[6][0]["fixed_arity"] and by_line[6][0]["in_macro"] and by_line[6][0]["certainty"] == "confirmed"
    assert 2 not in by_line and by_line[6][0]["spelling"][1] == 2          # a used macro's body is its uses' site
    assert "macro definition" in by_line[14][0]["reason"] and by_line[14][0]["certainty"] == "unknown"
    col4 = by_line[7][0]["fields"][3]
    assert col4["shape"] == "conditional_literal" and col4["sentinel_when"] == "nonzero" and col4["condition_column"] is None
    assert by_line[9][0]["certainty"] == "unknown" and "preprocessor branch" in by_line[9][0]["reason"]
    assert by_line[11][0]["kind"] == "text" and not by_line[11][0]["fixed_arity"]
