from django import template

register = template.Library()


@register.filter
def whisper(value):
    return value.lower()
