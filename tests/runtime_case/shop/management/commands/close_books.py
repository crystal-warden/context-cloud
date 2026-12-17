from django.core.management.base import BaseCommand


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("day")

    def handle(self, *args, **options):
        return None

    def _tidy(self):
        return None
