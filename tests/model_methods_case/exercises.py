"""Every pattern run once, so a trace shows which method each call reaches."""
from django.contrib.contenttypes.models import ContentType
from django_scopes import scope, scopes_disabled

from catalog.owned import Contract, Job, Lease
from catalog.owned import Employer as CatalogEmployer
from shared.models import Employer, Landlord, target_label_of
from catalog.models import Book, Circle, Described, Gadget, Gizmo, Item, Magazine, Note, Shape, Square
from catalog.views import ShelfView
from conference.models import Event, Organizer, Room, Session, Speaker, Talk, Venue
from review.models import Review
from review.models import Talk as ReviewedTalk


def summarise(item: Described):
    return item.label() + item.summary()


def label_of(item: Item):
    return item.label()


def conference_scoped():
    organizer = Organizer.objects.create(name="o")
    with scopes_disabled():
        event = Event.objects.create(organizer=organizer, name="e")
    with scope(organizer=organizer):
        event = Event.objects.get(name="e")
        event.describe()
        event.organizer_label()
        event.greeting()
        organizer.settings.get("greeting")
        Event(organizer=organizer, name="x").describe()
        Organizer(name="y").describe()
        organizer.events_named().first().describe()
    with scope(event=event):
        talk = Talk.objects.create(event=event, title="t")
        Speaker.objects.create(event=event, name="s").event_label()
        talk.describe()
        talk.event_label()
        talk.event_checks()
        talk.sibling_labels()
        talk.first_sibling_label()
        talk.scoped_label()
        event.talk_labels()
        event.speakers.first().describe()
        Talk.objects.get(pk=talk.pk).describe()
    organizer.describe()
    return event, talk


def conference_rules():
    venue = Venue.objects.create(name="v")
    room = Room.objects.create(venue=venue, name="r")
    venue.describe()
    venue.perm_name()
    room.describe()
    room.venue_label()
    room.perm_name()
    Venue.get_perm("x")
    Room.get_perm("x")


def review_same_names(talk):
    reviewed = ReviewedTalk.objects.create(event=talk.event, score=3)
    review = Review.objects.create(talk=reviewed, conference_talk=talk)
    reviewed.describe()
    reviewed.event_label()
    review.talk_label()
    review.conference_talk_label()
    review.talk.describe()
    review.conference_talk.describe()
    reviewed.reviews.first().describe()
    talk.conference_reviews.first().describe()
    talk.event.review_talks.first().describe()


def catalog_inheritance():
    book = Book.objects.create(title="b")
    magazine = Magazine.objects.create(title="m")
    for item in (book, magazine):
        summarise(item)
        item.summary()
    Gadget.objects.create(title="g")
    gizmo = Gizmo.objects.get(title="g")
    gizmo.label()
    gizmo.gadget_label()
    Gadget.objects.get(title="g").label()
    Gadget.objects.get(title="g").gadget_label()
    label_of(Item.objects.get(title="g"))
    label_of(Item.objects.get(title="g").gadget)
    Item.objects.get(title="g").label()
    Item.objects.filter(title="g").first().gadget.label()
    Note.objects.create(target=book)
    Note.objects.create(target=magazine)
    for note in Note.objects.all():
        note.target_label()
        note.target.label()
    book.first_note_label()
    magazine.notes.first().target_label()
    ContentType.objects.get_for_model(Book).get_object_for_this_type(pk=book.pk).label()


def catalog_rebuilt():
    Shape.objects.create(kind="circle")
    Shape.objects.create(kind="square")
    for shape in Shape.objects.all():
        shape.area()
    Shape.objects.first().area()
    Circle.objects.first().area()
    Square.objects.first().area()


def catalog_view():
    magazine = Magazine.objects.first()
    view = ShelfView()
    view.kwargs = {"pk": magazine.pk}
    view.heading()
    view.get_object().label()


def every_manager(event, talk):
    """The same query shapes on each model, so a manager's model can be told from another's."""
    organizer = event.organizer
    with scopes_disabled():
        Organizer.objects.first().describe()
        Event.objects.first().describe()
        Talk.objects.first().describe()
        Speaker.objects.first().describe()
        Venue.objects.first().describe()
        Room.objects.first().describe()
        ReviewedTalk.objects.first().describe()
        Review.objects.first().describe()
        Event.objects.filter(pk=event.pk).first().describe()
        Talk.objects.filter(pk=talk.pk).first().describe()
        Speaker.objects.filter(pk=1).first().describe()
        Event.objects.all()[0].describe()
        Talk.objects.all()[0].describe()
        Speaker.objects.all()[0].describe()
        Talk.objects.get_or_create(event=event, title="t")[0].describe()
        Speaker.objects.get_or_create(event=event, name="s")[0].describe()
        Talk.objects.order_by("pk").last().describe()
        Speaker.objects.order_by("pk").last().describe()
        Talk.objects.select_related("event").first().event.describe()
        manager = Talk.objects
        manager.first().describe()
        other = Speaker.objects
        other.first().describe()
        Talk.objects.with_scope(event=event).first().describe()
        Speaker.objects.with_scope(event=event).first().describe()
        Talk.objects.with_scopes_disabled().first().describe()
        Speaker.objects.with_scopes_disabled().first().describe()
    with scopes_disabled():
        speaker = event.speakers.first()
    for person in (talk, speaker, organizer):
        person.describe()


def shared_bases():
    employer = Employer.objects.create()
    landlord = Landlord.objects.create()
    job = Job.objects.create(owner=employer)
    lease = Lease.objects.create(owner=landlord)
    for owned in (job, lease):
        owned.owner_label()
        owned.parent_label()
        owned.helper_label()
        owned.named_label()
    Contract.objects.create(target=CatalogEmployer.objects.create()).target_label()
    Contract.objects.first().target.describe()
    contract = Contract.objects.first()
    contract.compare_label(contract)
    contract.local_label()
    contract.named_target_label()
    contract.unpacked_target_label()
    contract.direct_label()
    target_label_of(contract)


def field_flows(event):
    session = Session.objects.create(event=event, cleaned=event, plain=event)
    session.hosts.add(event)
    session.named_check()
    session.unpacked_check()
    session.walrus_check()
    session.loop_check()
    session.comprehension_check()
    session.hosts_check()
    session.passed_check()
    session.overriding_field_check()
    session.plain_field_check()
    session.kept_plain_check()
    session.own_field_check()


def run():
    event, talk = conference_scoped()
    conference_rules()
    review_same_names(talk)
    every_manager(event, talk)
    shared_bases()
    with scopes_disabled():
        field_flows(event)
    catalog_inheritance()
    catalog_rebuilt()
    catalog_view()
