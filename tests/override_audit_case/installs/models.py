from django.db import models


class Conference(models.Model):
    def label(self):
        return "installs.Conference.label"


class Event(models.Model):
    def label(self):
        return "installs.Event.label"


class Speaker(models.Model):
    def slabel(self):
        return "installs.Speaker.slabel"


class OtherSpeaker(models.Model):
    def slabel(self):
        return "installs.OtherSpeaker.slabel"


class Base(models.Model):
    STATES = [("a", "A"), ("b", "B")]
    state = models.CharField(max_length=1, choices=STATES, default="a")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, null=True)

    class Meta:
        abstract = True

    def get_state_display(self):
        return "installs.Base.get_state_display"

    def show_state(self):
        return self.get_state_display()

    def show_event(self):
        return self.event.label()

    @property
    def speaker(self):
        return Speaker()

    def show_speaker(self):
        return self.speaker.slabel()


class Child(Base):
    event = models.ForeignKey(Conference, on_delete=models.CASCADE, null=True)
    speaker = models.ForeignKey(OtherSpeaker, on_delete=models.CASCADE, null=True)


class Talk(models.Model):
    def get_absolute_url(self):
        return "installs.Talk.get_absolute_url"

    def link(self):
        return self.get_absolute_url()

    def own_label(self):
        return "installs.Talk.own_label"

    def show_own(self):
        return self.own_label()


def talk_link(talk: Talk):
    return talk.get_absolute_url()


def child_state(child: Child):
    return child.get_state_display()


def talk_own(talk: Talk):
    return talk.own_label()
