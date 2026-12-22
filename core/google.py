"""Sign in with Google: the OpenID Connect redirect flow, over plain requests.

The profile is fetched from Google over TLS with a token we exchanged ourselves,
so there is no ID token to verify and no Google script on our pages.
"""
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.utils.crypto import get_random_string

from .models import GoogleAccount

AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
PROFILE_URL = 'https://openidconnect.googleapis.com/v1/userinfo'


class SignInError(Exception):
    """Safe to show to the visitor."""


def enabled():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def authorize_url(redirect_uri, state):
    return f'{AUTH_URL}?' + urlencode({
        'client_id': settings.GOOGLE_CLIENT_ID,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'prompt': 'select_account',
    })


def fetch_profile(code, redirect_uri):
    try:
        token = requests.post(TOKEN_URL, timeout=10, data={
            'code': code,
            'client_id': settings.GOOGLE_CLIENT_ID,
            'client_secret': settings.GOOGLE_CLIENT_SECRET,
            'redirect_uri': redirect_uri,
            'grant_type': 'authorization_code',
        })
        token.raise_for_status()
        profile = requests.get(PROFILE_URL, timeout=10, headers={
            'Authorization': f"Bearer {token.json()['access_token']}"})
        profile.raise_for_status()
        return profile.json()
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise SignInError('Google sign-in did not complete. Please try again.') from exc


@transaction.atomic
def user_for(profile):
    """The account for a Google profile, as (user, password_was_replaced)."""
    sub, email = profile.get('sub'), profile.get('email', '')
    if not sub or not email or profile.get('email_verified') is not True:
        raise SignInError('Your Google account needs a verified email address.')

    # `sub` is the identity. An email address can change hands; this cannot.
    linked = GoogleAccount.objects.select_related('user').filter(sub=sub).first()
    if linked:
        user, replaced = linked.user, False
    else:
        user, replaced = _adopt_or_create(profile, email)
        GoogleAccount.objects.create(user=user, sub=sub)

    if not user.is_active:
        raise SignInError('This account is closed.')
    return user, replaced


def connect(user, profile):
    """Link Google to the account already logged in, leaving its password alone.

    The only way in for staff: `user_for` never links them by email address.
    """
    if not profile.get('sub'):
        raise SignInError('Google sign-in did not complete. Please try again.')
    if GoogleAccount.objects.filter(Q(sub=profile['sub']) | Q(user=user)).exists():
        raise SignInError('That Google account, or this one, is already connected.')
    GoogleAccount.objects.create(user=user, sub=profile['sub'])


def _adopt_or_create(profile, email):
    # A random password rather than an unusable one: Django's password reset
    # skips accounts whose password is unusable.
    password = get_random_string(50)
    matches = list(User.objects.filter(email__iexact=email)[:2])
    if not matches:
        username = email.split('@')[0][:100]
        if User.objects.filter(username__iexact=username).exists():
            username = f'{username}-{get_random_string(8).lower()}'
        return User.objects.create_user(
            username, email=email, password=password,
            first_name=profile.get('given_name', '')[:150]), False

    # Google only vouches for who owns an address today when it hosts it.
    google_hosted = email.lower().endswith('@gmail.com') or profile.get('hd')
    user = matches[0]
    if (len(matches) > 1 or not google_hosted or user.is_staff
            or GoogleAccount.objects.filter(user=user).exists()):
        raise SignInError('You already have an account with this email. '
                          'Please log in with your password.')

    # Signup never verified this address, so whoever set the password may not be
    # its owner. Replacing it locks them out and ends their sessions.
    user.set_password(password)
    user.save(update_fields=['password'])
    return user, True
