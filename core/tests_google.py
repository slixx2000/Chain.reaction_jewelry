from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import GoogleAccount

PROFILE = {'sub': '111', 'email': 'ada@gmail.com', 'email_verified': True, 'given_name': 'Ada'}


@override_settings(GOOGLE_CLIENT_ID='id', GOOGLE_CLIENT_SECRET='secret')
class GoogleSignInTests(TestCase):
    def setUp(self):
        cache.clear()

    def sign_in(self, next_url='', state=None, **profile):
        start = self.client.get(reverse('core:google_start'), {'next': next_url})
        sent = parse_qs(urlparse(start.url).query)['state'][0]
        with patch('core.google.fetch_profile', return_value=PROFILE | profile) as self.fetch:
            return self.client.get(reverse('core:google_callback'),
                                   {'code': 'c', 'state': sent if state is None else state})

    def signed_in_as(self):
        return self.client.session.get('_auth_user_id')

    def test_new_visitor_gets_an_account_and_returns_to_it_next_time(self):
        self.sign_in()
        user = User.objects.get()
        self.assertEqual((user.email, user.first_name, user.is_staff), ('ada@gmail.com', 'Ada', False))
        self.assertTrue(user.has_usable_password())  # or password reset ignores them
        self.client.logout()
        self.sign_in(email='renamed@gmail.com')  # same sub
        self.assertEqual(self.signed_in_as(), str(user.pk))
        self.assertEqual(User.objects.count(), 1)

    def test_bag_survives_signing_in(self):
        session = self.client.session
        session['cart_key'] = {'5': {'quantity': 1}}
        session.save()
        self.sign_in()
        self.assertEqual(self.client.session['cart_key'], {'5': {'quantity': 1}})

    def test_wrong_or_reused_state_is_refused(self):
        for state in ('', 'forged'):
            self.sign_in(state=state)
            self.fetch.assert_not_called()
            self.assertIsNone(self.signed_in_as())
        with patch('core.google.fetch_profile') as fetch:
            self.client.get(reverse('core:google_callback'), {'code': 'c', 'state': ''})
        fetch.assert_not_called()

    def test_linking_locks_out_whoever_registered_the_address(self):
        squatter = User.objects.create_user('squatter', 'Ada@gmail.com', 'known-password')
        other_browser = self.client_class()
        other_browser.force_login(squatter)
        self.sign_in()
        self.assertEqual(self.signed_in_as(), str(squatter.pk))
        self.assertFalse(self.client.login(username='squatter', password='known-password'))
        self.assertFalse(other_browser.get('/').wsgi_request.user.is_authenticated)

    def test_accounts_that_must_not_be_taken_over(self):
        User.objects.create_user('boss', 'ada@gmail.com', 'pw', is_staff=True)
        User.objects.create_user('joe', 'joe@other.example', 'pw')
        self.sign_in()
        self.assertIsNone(self.signed_in_as())
        self.sign_in(sub='222', email='joe@other.example')  # Google does not host it
        self.assertIsNone(self.signed_in_as())
        self.assertTrue(User.objects.get(username='boss').check_password('pw'))
        self.assertTrue(User.objects.get(username='joe').check_password('pw'))
        self.assertFalse(GoogleAccount.objects.exists())

    def test_unverified_email_and_closed_accounts_are_refused(self):
        self.sign_in(email_verified=False)
        self.assertFalse(User.objects.exists())
        self.sign_in()
        self.client.logout()
        User.objects.update(is_active=False)
        self.sign_in()
        self.assertIsNone(self.signed_in_as())

    def test_taken_username_and_redirects(self):
        User.objects.create_user('ada', 'someone@else.example', 'pw')
        self.assertRedirects(self.sign_in(next_url='/orders/'), '/orders/', fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), 2)
        self.client.logout()
        self.assertRedirects(self.sign_in(next_url='https://evil.example/'), '/')

    def test_google_being_down_is_a_message_not_a_crash(self):
        import requests
        self.client.get(reverse('core:google_start'))
        state = self.client.session['google_state']
        with patch('core.google.requests.post', side_effect=requests.Timeout):
            response = self.client.get(reverse('core:google_callback'),
                                       {'code': 'c', 'state': state}, follow=True)
        self.assertContains(response, 'did not complete')

    def test_button_only_shows_when_configured(self):
        for name in ('core:login', 'core:signup'):
            self.assertContains(self.client.get(reverse(name)), 'Continue with Google')
            with override_settings(GOOGLE_CLIENT_ID=''):
                self.assertNotContains(self.client.get(reverse(name)), 'Continue with Google')
        with override_settings(GOOGLE_CLIENT_ID=''):
            self.assertEqual(self.client.get(reverse('core:google_start')).status_code, 404)
