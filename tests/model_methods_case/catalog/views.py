from django.views.generic import DetailView

from catalog.models import Book, Magazine


class ShelfView(DetailView):
    model = Book

    def get_object(self, queryset=None):
        return Magazine.objects.get(pk=self.kwargs["pk"])

    def heading(self):
        return self.get_object().label()
