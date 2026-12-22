"""Rate limiting: who is asking, and an honest 429 rather than a bare 403."""
import ipaddress

from django.http import JsonResponse
from django.shortcuts import render
from django_ratelimit.exceptions import Ratelimited


def client_ip(request):
    """The visitor's address, as reported by the proxy directly in front of us.

    Only the last X-Forwarded-For entry is used: that one is written by our own
    proxy, anything before it can be typed in by the client.
    """
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[-1].strip()
    try:
        return str(ipaddress.ip_address(forwarded))
    except ValueError:
        return request.META['REMOTE_ADDR']


class RateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if not isinstance(exception, Ratelimited):
            return None

        wants_json = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or 'application/json' in request.headers.get('Accept', '')
        )
        if wants_json:
            return JsonResponse(
                {'detail': 'Too many requests. Please slow down.'}, status=429)

        return render(request, '429.html', status=429)
