"""Models written the way the documentation and source of urlman, django-i18nfield and django-context-decorator suggest,
and plain Python patterns that can make a type reader pick a same named method of another class."""
import functools

import urlman
from django.db import models
from django.utils.functional import cached_property
from i18nfield.fields import I18nCharField


class Helper:
    """What a descriptor gives back. It shares method names with the models."""

    def __init__(self, owner):
        self.owner = owner

    def describe(self):
        return "helper"

    def summary(self):
        return "helper summary"


class Handle:
    def __get__(self, instance, cls=None):
        return Helper(instance)


class Untyped:
    """A descriptor whose result a reader cannot follow."""

    def __get__(self, instance, cls=None):
        return functools.partial(Helper, instance)()


class Mixed:
    """A descriptor that gives the model itself on the class and a helper on an instance."""

    def __get__(self, instance, cls=None):
        if instance is None:
            return self
        return Helper(instance)


class Holder(models.Model):
    name = models.CharField(max_length=50, default="h")
    handle = Handle()
    untyped = Untyped()
    mixed = Mixed()

    def describe(self):
        return "holder"

    def summary(self):
        return "holder summary"

    def through_handle(self):
        return self.handle.describe()

    def through_untyped(self):
        return self.untyped.describe()

    def through_mixed(self):
        return self.mixed.summary()


class Delegating(models.Model):
    """`__getattr__` hands any other name to the related object."""

    holder = models.ForeignKey(Holder, on_delete=models.CASCADE)

    def __getattr__(self, name):
        if name.startswith("_") or name == "holder":
            raise AttributeError(name)
        return getattr(self.holder, name)

    def own(self):
        return self.describe()


class Plain(models.Model):
    def describe(self):
        return "plain"

    def summary(self):
        return "plain summary"


class Aliased(models.Model):
    """A name bound to a function of this class, of another class, and by partialmethod."""

    def _impl(self, short=False):
        return "short" if short else "long"

    describe = _impl
    summary = Holder.describe
    brief = functools.partialmethod(_impl, short=True)

    @cached_property
    def helper(self):
        return Helper(self)

    def uses_helper(self):
        return self.helper.describe()

    def uses_alias(self):
        return self.describe()

    def uses_other(self):
        return self.summary()

    def uses_brief(self):
        return self.brief()


class Maker(models.Model):
    @classmethod
    def build(cls):
        return Holder.objects.create()

    @classmethod
    def build_self(cls):
        return cls.objects.create()

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        return instance

    def describe(self):
        return "maker"


class SubMaker(Maker):
    @classmethod
    def build(cls):
        return Plain.objects.create()

    def describe(self):
        return "submaker"


class Redirect(models.Model):
    """A model whose class method builds another model, through a variable and through `cls`."""

    @classmethod
    def make(cls):
        made = Plain.objects.create()
        return made

    @staticmethod
    def make_static():
        return Holder.objects.create()

    def describe(self):
        return "redirect"


class Base(models.Model):
    class Meta:
        abstract = True

    def render(self):
        return "base"

    def describe(self):
        return "base describe"


class Left(Base):
    class Meta:
        abstract = True

    def describe(self):
        return "left " + super().describe()


class Right(Base):
    class Meta:
        abstract = True

    def describe(self):
        return "right describe"

    def render(self):
        return "right"


class Diamond(Left, Right):
    """Python runs `Right.render` first, then `Base.render`, since `Base` must follow both of its heirs."""

    def use(self):
        return self.render()


class DeepDiamond(Diamond):
    def use_deep(self):
        return self.render()


class MixA(models.Model):
    class Meta:
        abstract = True

    def label(self):
        return "a"


class MixB(models.Model):
    class Meta:
        abstract = True

    def label(self):
        return "b"

    def other(self):
        return "b other"


class Both(MixA, MixB):
    def use(self):
        return self.label() + self.other()


class Wrapper:
    """Plain classes: a diamond that depth first search orders wrongly."""

    def run(self):
        return "wrapper"


class Top:
    def run(self):
        return "top"


class Side(Top):
    pass


class Other(Top):
    def run(self):
        return "other"


class Joined(Side, Other):
    def use(self):
        return self.run()


class Replaced(models.Model):
    def describe(self):
        return "original"

    def summary(self):
        return "original summary"

    def use(self):
        return self.describe() + self.summary()


def _replacement(self):
    return "replacement"


Replaced.describe = _replacement
setattr(Replaced, "summary", _replacement)


class Dynamic(models.Model):
    holder = models.ForeignKey(Holder, on_delete=models.CASCADE)

    def describe(self):
        return "dynamic"

    def by_name(self):
        return getattr(self, "describe")() + getattr(self.holder, "describe")()

    def by_default(self):
        return getattr(self.holder, "summary", None)()


class Event(models.Model):
    """A model with the nested `urls` class of urlman and a field of django-i18nfield."""

    slug = models.SlugField(default="ev")
    name = I18nCharField(max_length=190, default=dict)

    class urls(urlman.Urls):
        base = "/{self.slug}/"
        edit = "{base}edit/"
        delete = "{edit}delete/"

    def describe(self):
        return "event"

    def full(self):
        return "event full"

    def get_url(self, name):
        return "event get_url"

    def link(self):
        return self.urls.base

    def full_link(self):
        return self.urls.edit.full()

    def named_link(self):
        return self.urls.get_url("base")

    def localized(self):
        return self.name.localize("en")

    def localize(self, language):
        return "event localize " + language


class Talk(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE)
    title = I18nCharField(max_length=190, default=dict)

    class urls(urlman.Urls):
        base = "{self.event.urls.base}talk/{self.pk}/"

        def get_hostname(self, url):
            return "talks.example"

    def describe(self):
        return "talk"

    def localize(self, language):
        return "talk localize " + language

    def map(self, function):
        return "talk map"

    def event_describe(self):
        return self.event.describe()

    def event_localize(self):
        return self.event.localize("en")

    def event_full(self):
        return self.event.full()

    def title_localize(self):
        return self.title.localize("en")

    def title_map(self):
        return self.title.map(str)

    def link(self):
        return self.urls.base.full()

    def hostname(self):
        return self.urls.get_hostname("x")


class UrlsMixin(models.Model):
    class Meta:
        abstract = True

    def full(self):
        return "mixin full"


class Room(UrlsMixin):
    class urls(urlman.Urls):
        base = "/room/{self.pk}/"
        edit = "{base}edit/"

    def describe(self):
        return "room"

    def full_link(self):
        return self.urls.edit.full()

    def own_full(self):
        return self.full()


class Alpha(models.Model):
    kind = models.CharField(max_length=5, default="b")

    def speak(self):
        return "alpha speaks"

    def walk(self):
        return "alpha walks"


class Beta(models.Model):
    kind = models.CharField(max_length=5, default="a")

    def speak(self):
        return "beta speaks"

    def walk(self):
        return "beta walks"


class Patched(models.Model):
    def by_object(self):
        return "patched by_object"

    def by_path(self):
        return "patched by_path"

    def autospecced(self):
        return "patched autospecced"

    def spied(self):
        return "patched spied"

    def contexted(self):
        return "patched contexted"

    def multi_a(self):
        return "patched multi_a"

    def multi_b(self):
        return "patched multi_b"

    def monkeyed(self):
        return "patched monkeyed"

    def context_managed(self):
        return "patched context_managed"



class Decoy(models.Model):
    def by_object(self):
        return "decoy by_object"

    def by_path(self):
        return "decoy by_path"

    def autospecced(self):
        return "decoy autospecced"

    def spied(self):
        return "decoy spied"

    def contexted(self):
        return "decoy contexted"

    def multi_a(self):
        return "decoy multi_a"

    def multi_b(self):
        return "decoy multi_b"

    def monkeyed(self):
        return "decoy monkeyed"

    def context_managed(self):
        return "decoy context_managed"
