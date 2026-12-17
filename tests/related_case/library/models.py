from django.db import models


class Topic(models.Model):
    title = models.CharField(max_length=100)

    def recent_entries(self):
        return self.entry_set.order_by("-date_added")

    def newest(self):
        return self.entry_set.filter(published=True).first()


class Entry(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE)
    text = models.CharField(max_length=100)


class Remark(models.Model):
    entry = models.ForeignKey("Entry", on_delete=models.CASCADE, related_name="remarks")


class Secret(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="+")


class Tag(models.Model):
    label = models.CharField(max_length=20)


class Article(models.Model):
    tags = models.ManyToManyField(Tag)


class Category(models.Model):
    parent = models.ForeignKey("self", null=True, on_delete=models.CASCADE, related_name="children")


class ShelfManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset()


class Shelf(models.Model):
    objects = ShelfManager()
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="shelves")


class Cart(models.Model):
    owner = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="items")


class Order(models.Model):
    buyer = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="items")


class Linked(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="%(class)s_links")

    class Meta:
        abstract = True


class Bookmark(Linked):
    pass


class Highlight(Linked):
    pass


class Stamped(models.Model):
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE)

    class Meta:
        abstract = True


class Seal(Stamped):
    pass
