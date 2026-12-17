from django import template

register = template.Library()


@register.filter
def orphaned(value):
    return value
