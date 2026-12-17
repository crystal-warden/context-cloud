from journal.models import Notebook


def index(request):
    return Notebook.objects.all()


def detail(request, notebook_id):
    return Notebook.objects.get(pk=notebook_id)
