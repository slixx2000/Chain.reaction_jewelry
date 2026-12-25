from item.models import Item


class Cart:
    """Session bag. Every piece is one of a kind, so a line is always quantity 1."""

    def __init__(self, request):
        self.session = request.session
        # Not stored until something is added: this runs on every page, and
        # storing an empty bag left a session row behind for each passing bot.
        self.cart = self.session.get('cart_key') or {}

    def add(self, item):
        self.cart[str(item.id)] = {'quantity': 1}
        self.save()

    def save(self):
        self.session['cart_key'] = self.cart

    def remove(self, item):
        item_id = str(item.id)
        if item_id in self.cart:
            del self.cart[item_id]
            self.save()

    def clear(self):
        self.cart = {}
        self.save()

    def __iter__(self):
        items = Item.objects.filter(id__in=self.cart.keys())
        found = {str(item.id): item for item in items}

        # Drop ids whose item no longer exists, otherwise iteration KeyErrors.
        stale = [item_id for item_id in self.cart if item_id not in found]
        if stale:
            for item_id in stale:
                del self.cart[item_id]
            self.save()

        # The stored quantity is ignored: older sessions may still hold more.
        for item in found.values():
            yield {'item': item, 'quantity': 1, 'total_price': item.price}

    def __len__(self):
        return len(self.cart)

    def get_total_price(self):
        return sum(item['total_price'] for item in self)
