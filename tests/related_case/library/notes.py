from django.db import models


class Note(models.Model):
    topic = models.ForeignKey("Topic", on_delete=models.CASCADE, related_name="notes")
