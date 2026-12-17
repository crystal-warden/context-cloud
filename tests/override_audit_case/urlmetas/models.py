from django.db import models
from urlman import Urls


class EventUrls(Urls):
    base = "/event/{self.pk}"

    def get_scheme(self, url):
        return "https"


class Event(models.Model):
    class urls(EventUrls):
        public = "/event/{self.pk}/public{edit}"

        def edit(self):
            return "/edit/" + self.slug_text()

        def slug_text(self):
            return "urlmetas.Event.urls.slug_text"

        def tagged(self):
            return "/tagged/" + self.code()

    def slug_text(self):
        return "urlmetas.Event.slug_text"

    def code(self):
        return "urlmetas.Event.code"


class Talk(models.Model):
    def code(self):
        return "urlmetas.Talk.code"

    class urls(Urls):
        base = "/talk"

        def code(self):
            return "urlmetas.Talk.urls.code"

        def detail(self):
            return "/d/" + self.code()
