def cart(request):
    return {"cart_size": len(request.session.get("cart", []))}


def for_jinja(request):
    return {}


def forgotten(request):
    return {}
