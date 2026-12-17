from django import template

register = template.Library()

DYNAMIC = "shop/dyn_card.html"


@register.inclusion_tag("shop/card.html")
def card():
    return {}


@register.inclusion_tag(filename="shop/loop_a.html")
def loop_a():
    return {}


@register.inclusion_tag("shop/loop_b.html")
def loop_b():
    return {}


@register.inclusion_tag(DYNAMIC)
def dyn_card():
    return {}


@register.inclusion_tag("shop/missing_card.html")
def missing_card():
    return {}


@register.inclusion_tag("shop/maybe_card.html")
def maybe_card():
    return {}


@register.inclusion_tag("shop/twice_card.html")
def twice_card():
    return {}


@register.simple_tag
def card_inner():
    return ""


@register.simple_tag
def loop_a_inner():
    return ""


@register.simple_tag
def loop_b_inner():
    return ""


@register.simple_tag
def dyn_inner():
    return ""


@register.simple_tag
def maybe_inner():
    return ""


@register.simple_tag
def twice_inner():
    return ""


@register.filter
def card_filter(value):
    return value


@register.filter
def card_if_filter(value):
    return value
