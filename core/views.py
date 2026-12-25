from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils.crypto import constant_time_compare, get_random_string
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_POST
from django_ratelimit.decorators import ratelimit
from item.models import Category
from . import google, images, storefront
from .forms import SignUpForm
from .models import SiteContent
# Create your views here.


def index(request):
    new_arrivals = storefront.new_arrivals()

    return render(request, 'core/index.html', {
        'site': SiteContent.load(),
        'hero_item': new_arrivals[0] if new_arrivals else None,
        'new_arrivals': new_arrivals,
        # The whole catalogue, not just the slice shown above.
        'available_count': storefront.available_items().count(),
        'best_sellers': storefront.best_sellers(),
        'reviews': storefront.reviews(),
        'categories': Category.objects.annotate(
            available_count=Count('items', filter=Q(items__is_sold=False))
        ).filter(available_count__gt=0),
    })

@cache_control(public=True, max_age=86400)
def share_image(request):
    """Link preview for every page that is not a product, led by the newest piece."""
    newest = storefront.new_arrivals(1)
    return HttpResponse(
        images.share_card(newest[0].image if newest else None,
                          'A curated jewelry edit', 'Lusaka, Zambia'),
        content_type='image/jpeg')


def contact(request):
    return render(request, 'core/contact.html')


def legal(request, page):
    """Terms, privacy, returns, delivery and sizes — static copy with a shared shell."""
    return render(request, f'core/{page}.html', {
        'contact_email': settings.REPLY_TO_EMAIL or (
            settings.ORDER_NOTIFY_EMAILS[0] if settings.ORDER_NOTIFY_EMAILS
            else settings.DEFAULT_FROM_EMAIL),
        'updated': settings.LEGAL_UPDATED,
    })

@ratelimit(key='ip', rate='3/h', method='POST', block=True)
def signup(request):
    if request.method == 'POST':
        form = SignUpForm(request.POST)
        if form.is_valid():
            form.save()

            return redirect('/login/')
            # You can add a success message or redirect to a login page here
    else:
        form = SignUpForm()
    return render(request, 'core/signup.html', {
        'form': form, 'google_enabled': google.enabled()})


def google_start(request):
    return _to_google(request, next_url=request.GET.get('next', ''))


@login_required
@require_POST
def google_connect(request):
    return _to_google(request, connect=request.user.pk)


def _to_google(request, next_url='', connect=None):
    if not google.enabled():
        raise Http404
    state = get_random_string(32)
    request.session['google_state'] = state
    request.session['google_next'] = next_url
    request.session['google_connect'] = connect
    return redirect(google.authorize_url(
        request.build_absolute_uri(reverse('core:google_callback')), state))


@ratelimit(key='ip', rate='20/5m', method='GET', block=True)
def google_callback(request):
    if not google.enabled():
        raise Http404
    # Popped, so a callback URL works once and only in the browser that asked.
    state = request.session.pop('google_state', '')
    next_url = request.session.pop('google_next', '')
    connect = request.session.pop('google_connect', None)
    try:
        if not state or not constant_time_compare(state, request.GET.get('state', '')):
            raise google.SignInError('That sign-in link has expired. Please try again.')
        if 'code' not in request.GET:  # They pressed Cancel at Google.
            raise google.SignInError('Google sign-in was cancelled.')
        if connect and connect != request.user.pk:
            raise google.SignInError('Please log in again before connecting Google.')
        profile = google.fetch_profile(
            request.GET['code'], request.build_absolute_uri(reverse('core:google_callback')))
        if connect:
            google.connect(request.user, profile)
            messages.success(request, f"Google connected: {profile.get('email', '')}. "
                                      'Your password still works too.')
            return redirect('dashboard:index')
        user, password_replaced = google.user_for(profile)
    except google.SignInError as exc:
        messages.error(request, str(exc))
        return redirect('dashboard:index' if connect and request.user.is_authenticated
                        else 'core:login')

    auth_login(request, user)
    if password_replaced:
        messages.warning(request, 'Your account now uses Google, and its old password no longer '
                                  'works. To set a new one, use "Forgot your password?".')
    if url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect('core:index')

def logout(request):
    auth_logout(request)
    messages.success(request, 'You have been logged out.')
    return redirect('core:index')
