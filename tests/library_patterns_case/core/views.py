from django.utils.functional import cached_property
from django.views.generic import TemplateView
from django_context_decorator import context

from core.models import Event, Holder, Plain, Talk


class EventView(TemplateView):
    template_name = "unused.html"

    @context
    @cached_property
    def event(self):
        return Event.objects.first()

    @context
    @property
    def talk(self):
        return Talk.objects.first()

    @context
    def holder(self):
        return Holder.objects.first()

    @cached_property
    def plain(self):
        return Plain.objects.first()

    def use(self):
        return self.event.describe() + self.talk.describe() + self.holder().describe() + self.plain.describe()

    def use_context(self):
        return self.get_context_data()


class SubView(EventView):
    @context
    @cached_property
    def event(self):
        return Plain.objects.first()

    def use_sub(self):
        return self.event.describe()
