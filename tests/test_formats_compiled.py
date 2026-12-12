"""Round 2 (d): whether a print is compiled into a build with given -D and -U flags (formats/compiled.py)."""
from contextcloud.formats.compiled import active, compiled_in, parse_flags

TEXT = """#include <stdio.h>
#define LOCAL 1
#if defined(TRACE) && LOCAL
int a;
#elif !defined(TRACE)
int b;
#else
int c;
#endif
#ifdef FROM_A_HEADER
int d;
#endif
#ifndef NO_MAIN
int main(void) { return 0; }
#endif
"""


def test_flags_are_read_in_order():
    assert parse_flags(["cc", "-DA", "-D", "B=2", "-UA", "-U", "C", "-O2"]) == ({"B": "2"}, {"A", "C"})


def test_the_preprocessor_under_flags():
    on = active(TEXT, {"TRACE": "1"}, set())
    assert on[4][0] is True and on[6][0] is False and on[8][0] is False
    off = active(TEXT, {}, {"TRACE"})
    assert off[4][0] is False and off[6][0] is True
    unknown = active(TEXT, {}, set())                       # TRACE named by no flag and no #define: not decided
    assert unknown[4][0] is None and unknown[6][0] is None
    assert unknown[11][0] is None                          # a header may define it
    assert active(TEXT, {"NO_MAIN": "1"}, set())[14] == (False, "#ifndef NO_MAIN")


def test_a_static_function_only_a_left_out_main_calls_is_out():
    functions = [{"name": "show", "static": True, "file": "f.c", "begin": 1, "end": 3, "refs": [["printf", 2]]},
                 {"name": "main", "static": False, "file": "f.c", "begin": 5, "end": 7, "refs": [["show", 6]]}]
    text = "static void show(void) {\n printf(\"a %d %d\\n\", 1, 2);\n}\n#ifndef NO_MAIN\nint main(void) {\n show();\n}\n#endif\n"
    site = {"file": "f.c", "line": 2}
    assert compiled_in(site, text, functions, [], {}, {"NO_MAIN"})[0] == "in"
    verdict, why = compiled_in(site, text, functions, [], {"NO_MAIN": "1"}, set())
    assert verdict == "out" and "show is a static function called only from main" in why
    assert compiled_in(site, text, functions, ["show"], {"NO_MAIN": "1"}, set())[0] == "in"   # a file scope table names it
    assert compiled_in(site, text, None, [], {"NO_MAIN": "1"}, set())[0] == "undecided"
