from django.db import models


class Common(models.Model):
    class Meta:
        abstract = True

    def m_attr(self):
        return "typed.bases.Common.m_attr"

    def go_attr(self):
        return self.m_attr()

    def m_star(self):
        return "typed.bases.Common.m_star"

    def go_star(self):
        return self.m_star()

    def m_alias(self):
        return "typed.bases.Common.m_alias"

    def go_alias(self):
        return self.m_alias()

    def m_call(self):
        return "typed.bases.Common.m_call"

    def go_call(self):
        return self.m_call()

    def m_cond(self):
        return "typed.bases.Common.m_cond"

    def go_cond(self):
        return self.m_cond()

    def m_tc(self):
        return "typed.bases.Common.m_tc"

    def go_tc(self):
        return self.m_tc()

    def m_tuple(self):
        return "typed.bases.Common.m_tuple"

    def go_tuple(self):
        return self.m_tuple()

    def m_type(self):
        return "typed.bases.Common.m_type"

    def go_type(self):
        return self.m_type()

    def m_func(self):
        return "typed.bases.Common.m_func"

    def go_func(self):
        return self.m_func()

    def m_plain(self):
        return "typed.bases.Common.m_plain"

    def go_plain(self):
        return self.m_plain()


__all__ = ["Common"]


def make_base():
    return Common


AliasBase = Common
