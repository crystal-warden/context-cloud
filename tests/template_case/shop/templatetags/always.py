from django import template

register = template.Library()


@register.filter
def always_on(value):
    return value
