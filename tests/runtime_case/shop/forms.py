from django import forms

from shop.models import Order


class CheckoutForm(forms.Form):
    email = forms.CharField()

    def clean(self):
        return {}

    def clean_email(self):
        return "x"

    def clean_unrelated(self):
        return "y"

    def save(self):
        return None


class OrderForm(forms.ModelForm):
    def clean_total(self):
        return 0

    def save(self, commit=True):
        return None
