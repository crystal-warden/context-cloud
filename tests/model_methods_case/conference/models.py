"""Models that use django-scopes managers and the rules permission base, as a conference application would."""
import rules
from django.db import models
from django_scopes import ScopedManager
from hierarkey.models import Hierarkey
from rules.contrib.models import RulesModel, RulesModelBase, RulesModelMixin


settings_hierarkey = Hierarkey(attribute_name="settings")
settings_hierarkey.add_default("greeting", "hello", str)


@settings_hierarkey.add(cache_namespace="conference")
class Organizer(RulesModel):
    name = models.CharField(max_length=50)

    class Meta:
        rules_permissions = {"view": rules.is_authenticated}

    def describe(self):
        return f"organizer {self.name}"

    def events_named(self):
        return Event.objects.filter(organizer=self)


@settings_hierarkey.add(cache_namespace="conference", parent_field="organizer")
class Event(RulesModel):
    organizer = models.ForeignKey(Organizer, on_delete=models.CASCADE, related_name="events")
    name = models.CharField(max_length=50)

    objects = ScopedManager(organizer="organizer")

    class Meta:
        rules_permissions = {"change": rules.is_staff}

    def describe(self):
        return f"event {self.name}"

    def clean(self):
        return "event clean"

    @classmethod
    def check(cls, **kwargs):
        return ["event check"]

    def organizer_label(self):
        return self.organizer.describe()

    def greeting(self):
        return self.settings.get("greeting")

    def talk_labels(self):
        return [talk.describe() for talk in self.talks.all()]


class Talk(RulesModel):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="talks")
    title = models.CharField(max_length=50)

    objects = ScopedManager(event="event")

    def describe(self):
        return f"talk {self.title}"

    def event_label(self):
        return self.event.describe()

    def event_checks(self):
        """Methods a field and a model both define, called on the model a foreign key leads to."""
        return [self.event.clean(), self.event.check(), self.event.full_clean()]

    def sibling_labels(self):
        return [talk.describe() for talk in Talk.objects.filter(event=self.event)]

    def first_sibling_label(self):
        return Talk.objects.filter(event=self.event).first().describe()

    def scoped_label(self):
        return Talk.objects.with_scopes_disabled().get(pk=self.pk).describe()


class Speaker(RulesModel):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="speakers")
    name = models.CharField(max_length=50)

    objects = ScopedManager(event="event")

    def describe(self):
        return f"speaker {self.name}"

    def event_label(self):
        return self.event.describe()


class PermissionBase(RulesModelMixin, models.Model, metaclass=RulesModelBase):
    """A project's own permission base, with the hook overridden."""

    class Meta:
        abstract = True

    @classmethod
    def preprocess_rules_permissions(cls, perms):
        perms.setdefault("view", rules.always_allow)

    @classmethod
    def get_perm(cls, perm_type):
        return "conference.%s_%s" % (perm_type, cls._meta.model_name)


class Venue(PermissionBase):
    name = models.CharField(max_length=50)

    class Meta:
        rules_permissions = {"change": rules.is_staff}

    def describe(self):
        return f"venue {self.name}"

    def perm_name(self):
        return self.get_perm("view")


class Room(PermissionBase):
    venue = models.ForeignKey(Venue, on_delete=models.CASCADE)
    name = models.CharField(max_length=50)

    def describe(self):
        return f"room {self.name}"

    def venue_label(self):
        return self.venue.describe()

    def perm_name(self):
        return self.get_perm("change")


class CleaningKey(models.ForeignKey):
    """A foreign key of the workspace that overrides a method the related model also has."""

    def clean(self, value, model_instance):
        return super().clean(value, model_instance)


class PlainKey(models.ForeignKey):
    """A foreign key of the workspace that adds nothing."""


class Shouting(models.CharField):
    """A field whose own method calls the field's `clean`, where the receiver really is the field object."""

    def shout(self):
        return self.clean("ab", None)


class Session(RulesModel):
    """Reads a foreign key into a name before it calls a method both the field and the related model have."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="sessions")
    cleaned = CleaningKey(Event, on_delete=models.CASCADE, related_name="cleaned_sessions")
    plain = PlainKey(Event, on_delete=models.CASCADE, related_name="plain_sessions")
    hosts = models.ManyToManyField(Event, related_name="hosted_sessions")
    title = Shouting(max_length=10, default="ab")

    def named_check(self):
        event = self.event
        return event.clean()

    def unpacked_check(self):
        first, second = self.event, self.event
        return first.clean() + second.clean()

    def walrus_check(self):
        if (found := self.event) is not None:
            return found.clean()

    def loop_check(self):
        for each in (self.event,):
            return each.clean()

    def comprehension_check(self):
        return [each.clean() for each in [self.event]]

    def hosts_check(self):
        return [host.clean() for host in self.hosts.all()]

    def passed_check(self):
        return clean_of(self.event)

    def overriding_field_check(self):
        return self.cleaned.clean()

    def plain_field_check(self):
        return self.plain.clean()

    def kept_plain_check(self):
        kept = self.plain
        return kept.clean()

    def own_field_check(self):
        return Shouting(max_length=3).shout() + models.CharField(max_length=3).clean("ab", None)


def clean_of(event):
    return event.clean()
