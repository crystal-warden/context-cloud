from typing import TYPE_CHECKING

from django.db import models

from typed import bases
from typed.bases import *  # noqa
from typed.bases import AliasBase, make_base

if TYPE_CHECKING:
    TCBase = models.Model
else:
    TCBase = Common

MIXINS = (Common,)


class ByAttr(bases.Common):
    def m_attr(self):
        return "typed.models.ByAttr.m_attr"


class ByStar(Common):
    def m_star(self):
        return "typed.models.ByStar.m_star"


class ByAlias(AliasBase):
    def m_alias(self):
        return "typed.models.ByAlias.m_alias"


class ByCall(make_base()):
    def m_call(self):
        return "typed.models.ByCall.m_call"


class ByTC(TCBase):
    def m_tc(self):
        return "typed.models.ByTC.m_tc"


class ByTuple(*MIXINS):
    def m_tuple(self):
        return "typed.models.ByTuple.m_tuple"


def m_type(self):
    return "typed.models.ByType.m_type"


ByType = type("ByType", (Common,), {"m_type": m_type, "__module__": "typed.models"})


def build():
    class ByFunc(Common):
        def m_func(self):
            return "typed.models.ByFunc.m_func"

        class Meta:
            app_label = "typed"
    return ByFunc


ByFunc = build()


def via_param_attr(obj: bases.Common):
    return obj.m_attr()


def via_param_tc(obj: Common):
    return obj.m_tc()


def via_param_call(obj: Common):
    return obj.m_call()


def via_param_tuple(obj: Common):
    return obj.m_tuple()


def via_param_type(obj: Common):
    return obj.m_type()


def via_param_func(obj: Common):
    return obj.m_func()


def via_param_plain(obj: Common):
    return obj.m_plain()


class Unrelated:
    def tick(self):
        return "typed.models.Unrelated.tick"

    def run_tick(self):
        return self.tick()


MadeUnrelated = type("MadeUnrelated", (Unrelated,), {"__module__": "typed.models"})
