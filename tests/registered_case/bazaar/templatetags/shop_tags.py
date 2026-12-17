from django import template

register = template.Library()


@register.filter
def money(value):
    return f"{value:.2f}"


@register.filter("shout")
def loud(value):
    return value.upper()


@register.filter(name="clip", is_safe=True)
def trim(value, length):
    return value[:length]


@register.simple_tag
def today():
    return "today"


@register.simple_tag(takes_context=True, name="greeting")
def greet(context):
    return "hello"


@register.inclusion_tag("bazaar/basket.html")
def basket(items):
    return {"items": items}


@register.tag
def stamp(parser, token):
    return None


@register.tag("banner")
def do_banner(parser, token):
    return None


def plain_filter(value):
    return value


def compiled(parser, token):
    return None


def in_header(value):
    return value


register.filter("plain", plain_filter)
register.tag("compiled", compiled)
register.filter(in_header)


def not_registered(value):
    return value
