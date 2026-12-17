from library.models import Article, Category, Entry, Tag, Topic


def typed(topic: Topic, entry: Entry):
    topic.entry_set.order_by("-date_added")
    topic.entry_set.all()
    topic.entry_set.filter(text="a").exclude(text="b")
    topic.entry_set.create(text="c")
    topic.entry_set.remove(entry)
    topic.shelves.filter(id=1)
    topic.secret_set.all()
    topic.entry_set.published()


def many(article: Article, tag: Tag):
    article.tags.add(tag)
    article.tags.count()
    article.tags.filter(label="x")
    tag.article_set.all()


def children(category: Category, other: Category):
    category.children.all()
    category.children.remove(other)


def declared(tag: Tag, topic: Topic):
    tag.entry_set.all()
    topic.notes.all()


def untyped(thing, number: int):
    thing.remarks.filter(text="x")
    thing.items.all()
    number.entry_set.all()


def inherited(topic: Topic, tag: Tag):
    topic.bookmark_links.all()
    topic.highlight_links.filter(id=1)
    tag.seal_set.all()
