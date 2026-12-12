"""A link resolver for the link tests: a test names `lib` by string and the resolver follows `m.work()` to `lib.work`."""
from contextcloud.links import Link, LinkResult

SETTINGS = "tests/settings.py"


def follow_lib(file, text, module, modules, read):
    if not file.startswith("tests/test_") or "m.work()" not in text or "lib" not in modules:
        return LinkResult()
    settings = read(SETTINGS) or ""
    line = next(number for number, written in enumerate(text.splitlines(), 1) if "m.work()" in written)
    link = Link(f"{module}.test_work", line, "lib.work", "m.work", True, f"the test names lib by string ({settings.strip()})")
    return LinkResult((link,), (SETTINGS,))
