"""Every pattern run once, so a trace shows which method each call reaches.

Each pattern gives a call whose receiver Jedi types as one model, where the program runs another model's method of the
same name, and the controls beside it that must stay certain. The wrong receivers are an overridden getter (a method, a
cached property, a property), an instance attribute written where Jedi does not read, and a bare string relation that
Django resolves in the app of the model holding the field."""
from functools import cached_property

from farm.models import Foal
from farm.models import Keeper as FarmKeeper
from zoo.animals import Animal
from zoo.models import Alpha, Beta, ProxyCreature, Stable, Tiger
from zoo.keepers import Keeper as ZooKeeper


# an overridden getter ------------------------------------------------------------------------------------------------
class BaseView:
    def get_object(self):
        return Alpha()

    def render(self):
        return self.get_object().overridden_method_label()


class BetaView(BaseView):
    def get_object(self):
        return Beta()


class BaseDetail:
    @cached_property
    def object(self):
        return Alpha()

    def render(self):
        return self.object.overridden_cached_label()


class BetaDetail(BaseDetail):
    @cached_property
    def object(self):
        return Beta()


class BaseProperty:
    @property
    def target(self):
        return Alpha()

    def render(self):
        return self.target.overridden_property_label()


class BetaProperty(BaseProperty):
    @property
    def target(self):
        return Beta()


class SameBase:
    def get_object(self):
        return Alpha()

    def render(self):
        return self.get_object().same_class_override_label()


class SameChild(SameBase):
    def get_object(self):
        return Alpha()


class SiblingBase:
    def get_object(self):
        return Alpha()


class SiblingAlpha(SiblingBase):
    def render(self):
        return self.get_object().sibling_override_label()


class SiblingBeta(SiblingBase):
    def get_object(self):
        return Beta()


class SuperBase:
    def get_object(self):
        return Alpha()

    def render(self):
        return self.get_object().super_override_label()


class SuperChild(SuperBase):
    def get_object(self):
        return super().get_object()


# an attribute written where Jedi does not read -------------------------------------------------------------------------
class Holder:
    def __init__(self):
        self.pet = Alpha()

    def swap(self, other):
        self.pet = other

    def run(self):
        return self.pet.swapped_attribute_label()


class Form:
    def __init__(self, instance=None):
        self.instance = instance if instance is not None else Alpha()

    def save(self):
        return self.instance.form_instance_label()


class BaseObjectView:
    def get(self):
        self.object = Alpha()
        return self.render()

    def render(self):
        return self.object.subclass_attribute_label()


class BetaObjectView(BaseObjectView):
    def get(self):
        self.object = Beta()
        return self.render()


class Steady:
    """The one write builds an Alpha, so the call is certain and right."""

    def __init__(self):
        self.pet = Alpha()

    def run(self):
        return self.pet.single_write_label()


class TypedWrites:
    """Every write builds an Alpha, in the class and in a subclass, so the call is certain and right."""

    def __init__(self):
        self.pet = Alpha()

    def reset(self):
        self.pet = Alpha()

    def run(self):
        return self.pet.typed_writes_label()


class TypedWritesChild(TypedWrites):
    def reset(self):
        self.pet = Alpha()


class SubclassWriteBase:
    def __init__(self):
        self.pet = Alpha()

    def run(self):
        return self.pet.subclass_write_label()


class SubclassWriteChild(SubclassWriteBase):
    def reset(self, other):
        self.pet = other


# a bare string relation read in another app --------------------------------------------------------------------------
def imported_name():
    animal = Animal(custodian=ZooKeeper())
    return animal.custodian.imported_name_label()


def concrete_child():
    tiger = Tiger(keeper=FarmKeeper())
    return tiger.keeper.concrete_child_label()


def proxy_child():
    return ProxyCreature(keeper=FarmKeeper()).keeper.proxy_child_label()


def same_app_child():
    foal = Foal(keeper=FarmKeeper())
    return foal.keeper.same_app_child_label()


def same_module():
    stable = Stable(resident=ZooKeeper())
    return stable.resident.same_module_label()


def run():
    BetaView().render()
    BetaDetail().render()
    BetaProperty().render()
    SameChild().render()
    SiblingAlpha().render()
    SuperChild().render()
    holder = Holder()
    holder.swap(Beta())
    holder.run()
    Form(instance=Beta()).save()
    BetaObjectView().get()
    Steady().run()
    typed = TypedWritesChild()
    typed.reset()
    typed.run()
    swapped = SubclassWriteChild()
    swapped.reset(Beta())
    swapped.run()
    imported_name()
    concrete_child()
    proxy_child()
    same_app_child()
    same_module()
