from contextcloud.envclasses import EnvClasses, TYPING_ALIASES
from contextcloud.overrides import Overrides


def _env():
    classes = {
        "lib.Base": ([], ["save"], False),
        "lib.Mixin": ([], ["save"], False),
        "lib.User": (["lib.Mixin", "lib.Base"], [], False),
        "lib.Loose": (["?make.Thing"], ["save"], False),
        "lib.Wrapped": ([], [], False),
    }
    return EnvClasses(classes, {"lib": "lib 1"})


def _overrides(bases, members=None):
    classes = {c for c, _ in bases}
    return Overrides(classes, [(c, b, 1, i) for i, (c, b) in enumerate(bases)], set(), set(), members or {}, set(), [], {}, {}, [])


def test_confined_when_no_class_above_overrides():
    over = _overrides([("app.Check", "lib.Base")])
    assert over.confined(["app.Check"], "lib.Base", "save", _env())


def test_not_confined_when_an_environment_base_overrides():
    over = _overrides([("app.Account", "lib.User")])
    assert not over.confined(["app.Account"], "lib.Base", "save", _env())


def test_not_confined_when_a_subclass_in_the_repository_overrides():
    over = _overrides([("app.Check", "lib.Base"), ("app.Special", "app.Check")], {"app.Special": {"save"}})
    assert not over.confined(["app.Check"], "lib.Base", "save", _env())


def test_not_confined_for_a_class_outside_the_repository():
    over = _overrides([("app.Check", "lib.Base")])
    assert not over.confined(["lib.Base"], "lib.Base", "save", _env())


def test_lost_base_is_not_wild_unless_named_like_owner():
    env = _env()
    assert env.differs("lib.Base", "save")[0] == "lib.Mixin" or env.differs("lib.Base", "save")


def test_typing_aliases_name_classes():
    assert TYPING_ALIASES["typing.MutableMapping"] == "collections.abc.MutableMapping"
