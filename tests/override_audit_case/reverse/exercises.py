from reverse import models as m


def run(out):
    day = m.Day.objects.create()
    m.Day.objects.create(when="2021-01-01")
    out("next", day.show_next())
    out("direct_next", str(day.get_next_by_when()))
    lib = m.Library.objects.create()
    try:
        out("books", lib.show_books())
    except Exception as error:
        out("books", repr(error))
    out("label", lib.show_label())
