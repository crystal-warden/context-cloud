from django.db import models


class Meta1(type):
    def __new__(mcs, name, bases, attrs):
        handlers = {k: v for k, v in attrs.items() if callable(v) and not k.startswith("__")}
        attrs = {k: v for k, v in attrs.items() if k not in handlers}
        attrs["handlers"] = handlers
        return super().__new__(mcs, name, bases, attrs)


class Router(metaclass=Meta1):
    def route(self):
        return self.target()

    def target(self):
        return "metas.Router.target"


class Page(models.Model):
    def target(self):
        return "metas.Page.target"

    def go(self):
        return Router.handlers["route"](self)


class Plain:
    def step(self):
        return self.finish()

    def finish(self):
        return "metas.Plain.finish"
