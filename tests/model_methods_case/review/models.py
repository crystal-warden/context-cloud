"""A second application whose models share their class names with those of the conference application."""
from django.db import models


class Talk(models.Model):
    event = models.ForeignKey("conference.Event", on_delete=models.CASCADE, related_name="review_talks")
    score = models.IntegerField(default=0)

    def describe(self):
        return f"reviewed talk {self.score}"

    def event_label(self):
        return self.event.describe()


class Review(models.Model):
    talk = models.ForeignKey(Talk, on_delete=models.CASCADE, related_name="reviews")
    conference_talk = models.ForeignKey("conference.Talk", on_delete=models.CASCADE, related_name="conference_reviews")

    def describe(self):
        return "review"

    def talk_label(self):
        return self.talk.describe()

    def conference_talk_label(self):
        return self.conference_talk.describe()
