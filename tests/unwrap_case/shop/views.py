from django.db import models
from django.http import HttpResponse
from django.views.generic import View

from shop.models import Child, Custom, Declared, FromQS, Hidden, Inherits, Patched, Plain, Sub, Tagged


class Page(View):
    def get(self, request):
        return HttpResponse("x")


class Cfg:
    @classmethod
    def make(cls, n):
        return n + 1

    @staticmethod
    def plain(n):
        return n * 2

    @classmethod
    def shifted(cls, n):
        return n + 100

    @classmethod
    def moved(cls, n):
        return n + 200


class CfgChild(Cfg):
    @classmethod
    def make(cls, n):
        return n + 10


def index(request):
    return HttpResponse("ok")


def run():
    out = []
    out.append(Plain.objects.create(name="a"))
    out.append(Plain.objects.filter(name="a").annotate(n=models.Value(1)).count())
    out.append(Plain.objects.all())
    out.append(Plain.objects.filter(name="a").all().first())
    out.append(Child.objects.create(label="c"))
    out.append(Sub.objects.create(name="s"))
    out.append(Custom.objects.filter(name="a").count())
    out.append(Custom.objects.active().count())
    out.append(Inherits.objects.create(name="i"))
    out.append(Declared.objects.create(name="d"))
    out.append(FromQS.objects.create(name="f"))
    out.append(Hidden.objects.create(name="h"))
    out.append(FromQS.objects.named("f").count())
    qs = Plain.objects.filter(name="a")
    out.append(qs.exclude(name="b").count())
    plain = Plain.objects.first()
    t = Tagged.objects.create(plain=plain)
    out.append(plain.tagged_set.filter(name="x").count())
    t.tags.add(plain)
    out.append(t.tags.count())
    out.append(Cfg.make(1))
    out.append(Cfg.plain(2))
    out.append(CfgChild.make(1))
    out.append(Page.as_view())
    return out


def patched():
    return Patched.objects.filter(name="p")


def patched_classmethods():
    return Cfg.shifted(1), Cfg.moved(2)
