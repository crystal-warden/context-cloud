from boutique import context


def render_with(request):
    return context.audited(request)
