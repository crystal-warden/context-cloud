"""The compiled rule (store._compiled): Jedi names a class of a compiled module `builtins.X` (`builtins.datetime.replace`
for `datetime.datetime.replace`), a name no running interpreter holds, and a program reaches the module's own class or its
pure Python twin (`_pydatetime.datetime.replace`) as the import chose."""
import builtins

from contextcloud.store import _compiled


def test_a_builtins_name_that_is_not_a_builtin_is_compiled():
    for target in ("builtins.datetime.replace", "builtins.date.strftime", "builtins.time.isoformat",
                   "builtins._lru_cache_wrapper.cache_clear", "builtins.MyList"):
        assert _compiled(target), target


def test_a_real_builtin_and_other_modules_are_not():
    for target in ("builtins.list.append", "builtins.str.format", "builtins.dict.items", "builtins.object.__init__",
                   "builtins.len", "datetime.datetime.replace", "_pydatetime.datetime.replace", "shapes.Base.step", None, ""):
        assert not _compiled(target), target
    assert hasattr(builtins, "list")
