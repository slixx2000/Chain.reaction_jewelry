"""What search engines are told to visit. The domain comes from the request, so
moving the shop to a new one needs no change here."""
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .storefront import available_items


class PageSitemap(Sitemap):
    def items(self):
        return ['core:index', 'item:items', 'core:contact', 'core:delivery',
                'core:size_guide', 'core:returns', 'core:terms', 'core:privacy']

    def location(self, name):
        return reverse(name)


class PieceSitemap(Sitemap):
    """Pieces still for sale; a sold one never comes back."""

    def items(self):
        return available_items().order_by('-created_at')


SITEMAPS = {'pages': PageSitemap, 'pieces': PieceSitemap}
