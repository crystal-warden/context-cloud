from urlmetas import models as m


def run(out):
    event = m.Event.objects.create()
    out("public", event.urls.public)
    out("full", event.urls.public.full())
    out("tagged", event.urls.tagged)
    talk = m.Talk.objects.create()
    out("detail", talk.urls.detail)
