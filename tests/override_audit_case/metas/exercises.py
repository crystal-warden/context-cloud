from metas import models as m


def run(out):
    out("router", m.Page().go())
    out("plain", m.Plain().step())
