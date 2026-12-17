from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import View
from rest_framework.views import APIView


def home(request):
    request.user.has_perm("shop.view")
    request.user.email_user("hello", "text")
    request.user.nonsense()
    request.user.is_authenticated
    return None


@login_required
def dashboard(request):
    request.user.has_perm("shop.change")
    request.user.set_password("secret")
    return None


class ArticleView(View):
    def get(self, request, *args, **kwargs):
        request.GET.get("page")
        request.session.get("cart")
        request.user.has_perm("shop.read")
        request.user.email_user("a", "b")
        return self.show()

    def show(self):
        self.request.GET.get("tab")
        self.request.get_host()
        self.request.user.check_password("shop.show")
        self.request.nonsense()

    @staticmethod
    def lookup(request):
        request.GET.get("static")


class MemberView(LoginRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        request.user.has_perm("shop.member")
        self.request.user.set_password("x")
        return None


class ReportView(APIView):
    def get(self, request, *args, **kwargs):
        request.GET.get("report")
        self.request.GET.get("report_again")
        return None


class LookupView(View):
    def post(self, request, *args, **kwargs):
        request = request.clone()
        request.GET.get("moved")
