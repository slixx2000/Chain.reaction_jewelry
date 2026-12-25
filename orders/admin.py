from urllib.parse import quote

from django.contrib import admin
from django.utils.html import format_html

from .emails import _absolute
from .models import Order, OrderItem, Review


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('item', 'name', 'price', 'quantity')
    can_delete = False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ('reference', 'full_name', 'phone', 'operator', 'total', 'status', 'created_at')
    list_filter = ('status', 'operator', 'created_at')
    search_fields = ('reference', 'full_name', 'phone', 'email', 'bila_collection_id')
    readonly_fields = (
        'reference', 'total', 'currency', 'bila_collection_id', 'bila_status',
        'failure_reason', 'created_at', 'updated_at', 'paid_at', 'review_link',
    )
    inlines = (OrderItemInline,)
    date_hierarchy = 'created_at'

    @admin.display(description='Ask for a review')
    def review_link(self, order):
        if order.status != Order.Status.PAID:
            return 'Available once the order is paid.'
        link = _absolute(order.review_path)
        text = f'Hi {order.full_name.split(" ")[0]}, how did we do? Leave Chain Reaction a review: {link}'
        return format_html('<a href="https://wa.me/{}?text={}" target="_blank" rel="noopener">Send on WhatsApp</a>'
                           '<br><small>or copy: {}</small>', order.phone, quote(text), link)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('stars', 'name', 'comment', 'order', 'created_at', 'is_approved')
    list_editable = ('is_approved',)
    list_filter = ('is_approved', 'rating')
    list_select_related = ('order',)
    readonly_fields = ('stars', 'name', 'comment', 'order', 'created_at')
    fieldsets = ((None, {
        'fields': ('stars', 'comment', 'name', 'order', 'created_at', 'is_approved'),
        'description': 'Hide spam, abuse, private details, or anything calling the pieces handmade. '
                       'Publish fair criticism too: the average shown on the site only counts what '
                       'you publish, so hiding bad reviews would mislead buyers.',
    }),)

    def has_add_permission(self, request):
        return False  # Only buyers write reviews.
