from django.db.models.manager import Manager


class ModelBase(type):
    def __new__(mcs, name, bases, attrs):
        cls = super().__new__(mcs, name, bases, attrs)
        manager = Manager()
        manager.model = cls
        cls.objects = manager
        return cls


class Model(metaclass=ModelBase):
    def __init__(self, **fields):
        for key, value in fields.items():
            setattr(self, key, value)
