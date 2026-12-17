from boutique.decorators import traced


def cart(request):
    request.GET.get("cart")
    request.user.email_user("hello")
    return {"cart_size": len(request.session.get("cart", []))}


def audited(request):
    request.get_host()
    return {}


@traced
def swapped(request):
    request.GET.get("swapped")
    return {}


def helper(request):
    request.GET.get("helper")
    return {}


def rebound(request):
    request = request.copy()
    request.GET.get("rebound")
    return {}
