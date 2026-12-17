from django import template

register = template.Library()


@register.filter
def twin(value):
    return value
