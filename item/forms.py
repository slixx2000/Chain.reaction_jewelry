from django import forms

from core.forms import INPUT   # one definition of the field styling, shared

from .models import Item


class ItemForm(forms.ModelForm):
    """Used for both create and edit."""

    class Meta:
        model = Item
        fields = ('category', 'name', 'description', 'material', 'size', 'price', 'image', 'badge', 'is_sold')
        widgets = {
            'category': forms.Select(attrs={'class': INPUT}),
            'name': forms.TextInput(attrs={'class': INPUT, 'placeholder': 'Item name'}),
            'description': forms.Textarea(attrs={
                'class': INPUT + ' resize-none',
                'placeholder': 'Item description',
                'rows': '4',
            }),
            'material': forms.TextInput(attrs={'class': INPUT, 'placeholder': 'Stainless steel'}),
            'size': forms.TextInput(attrs={'class': INPUT, 'placeholder': '50 cm chain, or ring size 9'}),
            'price': forms.NumberInput(attrs={
                'class': INPUT,
                'placeholder': 'Price',
                'step': '0.01',
                'min': '0',
            }),
            'image': forms.FileInput(attrs={'class': INPUT, 'accept': 'image/*'}),
            'badge': forms.Select(attrs={'class': INPUT}),
            'is_sold': forms.CheckboxInput(attrs={'class': 'w-5 h-5 accent-antique'}),
        }
        labels = {'size': 'Length or size', 'is_sold': 'Mark as sold', 'badge': 'Corner badge'}

    def clean_price(self):
        price = self.cleaned_data['price']
        if price <= 0:
            raise forms.ValidationError('Price must be greater than zero.')
        return price
