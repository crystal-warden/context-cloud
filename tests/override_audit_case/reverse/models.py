import datetime

from django.db import models


class Dated(models.Model):
    when = models.DateField(default=datetime.date(2020, 1, 1))

    class Meta:
        abstract = True

    def get_next_by_when(self, **kwargs):
        return "reverse.Dated.get_next_by_when"

    def show_next(self):
        return self.get_next_by_when()


class Day(Dated):
    pass


class Shelf(models.Model):
    class Meta:
        abstract = True

    def books(self):
        return "reverse.Shelf.books"

    def show_books(self):
        return self.books()

    def shelf_label(self):
        return "reverse.Shelf.shelf_label"

    def show_label(self):
        return self.shelf_label()


class Library(Shelf):
    pass


class Book(models.Model):
    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="books")
