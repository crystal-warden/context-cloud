from django import template

register = template.Library()


@register.filter
def special_filter(value):
    return value
