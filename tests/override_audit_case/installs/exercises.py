from installs import models as m


def run(out):
    c = m.Conference.objects.create()
    s = m.OtherSpeaker.objects.create()
    ch = m.Child.objects.create(event=c, speaker=s, state="b")
    out("state", ch.show_state())
    out("direct", ch.get_state_display())
    out("direct_first", m.Child.objects.first().get_state_display())
    out("event", ch.show_event())
    out("speaker", ch.show_speaker())
    t = m.Talk.objects.create()
    out("link", t.link())
    out("talk_link", m.talk_link(t))
    out("child_state", m.child_state(ch))
    out("own", t.show_own())
    out("talk_own", m.talk_own(t))
