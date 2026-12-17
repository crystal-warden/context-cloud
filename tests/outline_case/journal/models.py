from django.db import models


class Notebook(models.Model):
    title = models.CharField(max_length=80)
    created = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey("auth.User", on_delete=models.CASCADE, null=True)

    def __str__(self):
        return self.title


class Note(models.Model):
    notebook = models.ForeignKey(Notebook, on_delete=models.CASCADE, related_name="notes")
    body: str = models.TextField()
    labels = models.ManyToManyField("Label")
    pinned = models.BooleanField(default=False)
    shortcut = "not a field"

    class Meta:
        ordering = ["pinned"]

    def preview(self):
        return self.body[:40]


class Label(models.Model):
    text = models.CharField(max_length=20)


class PlainHelper:
    colour = models.CharField(max_length=3)
