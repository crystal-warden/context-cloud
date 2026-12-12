from shop.models import Plain
from shop.views import Page


def patched_names():
    return Page.as_view(), Plain.objects.create(name="p")
