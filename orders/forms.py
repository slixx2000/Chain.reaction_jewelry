from django import forms
from django.utils.html import format_html

from core.forms import INPUT, StyledFormMixin
from . import bila
from .models import Order, Review


class CheckoutForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = ('full_name', 'email', 'phone', 'delivery_address')
        widgets = {
            'full_name': forms.TextInput(attrs={'class': INPUT, 'placeholder': 'Your full name'}),
            'email': forms.EmailInput(attrs={'class': INPUT, 'placeholder': 'you@example.com (optional)'}),
            'phone': forms.TextInput(attrs={
                'class': INPUT, 'placeholder': '0977123456', 'inputmode': 'tel', 'autocomplete': 'tel',
            }),
            'delivery_address': forms.Textarea(attrs={
                'class': INPUT + ' resize-none', 'rows': '3',
                'placeholder': 'Where should we deliver? Include area and any landmarks.',
            }),
        }
        labels = {
            'phone': 'Mobile money number',
            'email': 'Email (optional)',
            'delivery_address': 'Delivery details',
        }
        help_texts = {
            'phone': 'MTN, Airtel or Zamtel. You will get a prompt on this phone to approve the payment.',
            'email': 'We send your receipt here. Leave it blank and you can still track the order on this device.',
        }

    def clean_phone(self):
        try:
            phone = bila.normalise_phone(self.cleaned_data['phone'])
            # Validate the operator here so checkout fails before we create an order.
            bila.detect_operator(phone)
        except ValueError as exc:
            raise forms.ValidationError(str(exc))
        return phone

    @property
    def operator(self):
        return bila.detect_operator(self.cleaned_data['phone'])


class ReviewForm(StyledFormMixin, forms.ModelForm):
    # Drawn as stars by the .rating styles in orders/review.html.
    rating = forms.TypedChoiceField(
        label='How did we do?', coerce=int,
        choices=[(n, format_html('<span aria-hidden="true">★</span><span class="sr-only">{} out of 5</span>', n))
                 for n in range(1, 6)],
        widget=forms.RadioSelect(attrs={'class': 'rating'}),
        error_messages={'required': 'Tap a star to rate us.'},
    )

    class Meta:
        model = Review
        fields = ('rating', 'comment', 'name')
        widgets = {
            'comment': forms.Textarea(attrs={
                'class': INPUT + ' resize-none', 'rows': '4',
                'placeholder': 'The piece, the delivery, anything we should do better',
            }),
        }
        labels = {'comment': 'Tell us more (optional)', 'name': 'Your name'}
        help_texts = {'name': 'Shown next to your review. A first name is enough.'}
