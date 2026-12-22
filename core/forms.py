from django import forms
from django.contrib.auth.forms import (AuthenticationForm, PasswordResetForm,
                                       SetPasswordForm, UserCreationForm)
from django.contrib.auth.models import User

# Editorial input: a single hairline under the field, no box. Shared by every
# form on the site — auth, checkout and the item forms all import this.
INPUT = (
    'w-full bg-transparent border-0 border-b border-ivory/30 px-0 py-2 '
    'text-ivory placeholder-ivory/50 focus:border-antique focus:outline-none '
    'focus:ring-0 transition-colors'
)


class StyledFormMixin:
    """Stamp the shared input styling on every widget instead of per field."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs.setdefault('class', INPUT)
            field.widget.attrs.setdefault('placeholder', field.label or name)


class LoginForm(StyledFormMixin, AuthenticationForm):
    """Accepts an email address in the username box, since that is what people type."""

    error_messages = AuthenticationForm.error_messages | {
        'invalid_login': "Those details don't match an account. Check your username or "
                         'email, and your password. Capital letters matter.',
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields['username']
        field.label = 'Username or email'
        field.widget.attrs['placeholder'] = field.label

    def clean(self):
        entered = self.cleaned_data.get('username', '')
        if '@' in entered:
            # Only when it points to exactly one account.
            matches = User.objects.filter(email__iexact=entered)[:2]
            if len(matches) == 1:
                self.cleaned_data['username'] = matches[0].username
        return super().clean()


class SignUpForm(StyledFormMixin, UserCreationForm):
    email = forms.EmailField(required=True)

    class Meta:
        model = User
        fields = ('username', 'email', 'password1', 'password2')

    def clean_email(self):
        email = self.cleaned_data['email']
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email already exists.')
        return email


class StyledPasswordResetForm(StyledFormMixin, PasswordResetForm):
    pass


class StyledSetPasswordForm(StyledFormMixin, SetPasswordForm):
    pass
