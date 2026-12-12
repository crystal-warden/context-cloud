from django.db import models


class Event(models.Model):
    pass


def run():
    event = Event.objects.create(name="x")
    rows = Event.objects.filter(name="x").all()
    return event, rows
