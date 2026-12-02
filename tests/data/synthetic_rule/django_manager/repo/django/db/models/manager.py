import functools

from django.db.models.query import QuerySet


class BaseManager:
    def __init__(self):
        self.model = None

    def get_queryset(self):
        return QuerySet(self.model)

    @classmethod
    def _get_queryset_methods(cls, queryset_class):
        def create_method(name, method):
            @functools.wraps(method)
            def manager_method(self, *args, **kwargs):
                return getattr(self.get_queryset(), name)(*args, **kwargs)
            return manager_method

        new_methods = {}
        for name in ("create", "filter", "all"):
            new_methods[name] = create_method(name, getattr(queryset_class, name))
        return new_methods

    @classmethod
    def from_queryset(cls, queryset_class):
        return type("Manager", (cls,), cls._get_queryset_methods(queryset_class))


class Manager(BaseManager.from_queryset(QuerySet)):
    pass
