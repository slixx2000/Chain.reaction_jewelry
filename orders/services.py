"""Order lifecycle. Everything that moves money or stock lives here, not in views."""
import logging

from django.db import transaction
from django.utils import timezone

from item.models import Item
from . import bila
from .emails import send_order_emails
from .models import Order, OrderItem

logger = logging.getLogger(__name__)

# How long an unpaid order keeps its pieces to itself. Long enough to enter a
# PIN, short enough that an abandoned checkout does not hide a piece for a day.
HOLD_MINUTES = 15


class OutOfStock(Exception):
    """A piece in the bag was sold before checkout completed."""

    def __init__(self, names):
        self.names = names
        super().__init__(', '.join(names))


class OnHold(Exception):
    """Another unpaid order is part-way through paying for a piece in the bag."""

    def __init__(self, order, names):
        self.order = order
        self.names = names
        super().__init__(', '.join(names))


@transaction.atomic
def create_order(cart, *, user, full_name, email, phone, operator, delivery_address):
    """Turn the session cart into a pending Order.

    Prices and availability are re-read from the database — the session is the
    customer's, so it is never trusted for money.
    """
    lines = list(cart)
    if not lines:
        raise ValueError('Your bag is empty.')

    item_ids = [line['item'].id for line in lines]
    items = Item.objects.select_for_update().filter(id__in=item_ids)
    by_id = {item.id: item for item in items}

    unavailable = [
        line['item'].name for line in lines
        if line['item'].id not in by_id or by_id[line['item'].id].is_sold
    ]
    if unavailable:
        raise OutOfStock(unavailable)

    held = OrderItem.objects.filter(
        item_id__in=item_ids,
        order__status=Order.Status.PENDING,
        order__created_at__gte=timezone.now() - timezone.timedelta(minutes=HOLD_MINUTES),
    ).select_related('order')
    if held:
        raise OnHold(held[0].order, sorted({line.name for line in held}))

    order = Order(
        user=user if user and user.is_authenticated else None,
        full_name=full_name, email=email, phone=phone, operator=operator,
        delivery_address=delivery_address,
        total=sum(by_id[line['item'].id].price * line['quantity'] for line in lines),
    )
    order.save()

    OrderItem.objects.bulk_create([
        OrderItem(
            order=order, item=by_id[line['item'].id],
            name=by_id[line['item'].id].name,
            price=by_id[line['item'].id].price,
            quantity=line['quantity'],
        )
        for line in lines
    ])

    return order


def start_payment(order):
    """Ask Bila to prompt the customer. Returns the collection payload."""
    data = bila.initiate_collection(
        amount=order.total,
        reference=order.reference,
        phone=order.phone,
        operator=order.operator,
        narration=f'Chain Reaction order {order.reference}',
        customer_name=order.full_name,
    )

    order.bila_collection_id = str(data.get('id') or '')
    order.bila_status = str(data.get('status') or '')
    order.save(update_fields=['bila_collection_id', 'bila_status', 'updated_at'])

    apply_collection_status(order, data)
    return data


@transaction.atomic
def apply_collection_status(order, data):
    """Move the order to its settled state. Safe to call repeatedly.

    Bila delivers the same result by webhook and by polling, so this must be
    idempotent — the first terminal state wins and later calls are no-ops.
    """
    order = Order.objects.select_for_update().get(pk=order.pk)
    status = str(data.get('status') or '').lower()

    if order.is_settled:
        return order

    order.bila_status = status

    if status in bila.SUCCESS_STATUSES:
        order.status = Order.Status.PAID
        order.paid_at = timezone.now()
        already_sold = _mark_items_sold(order)
        if already_sold:
            logger.error('Order %s paid for pieces that were already sold: %s',
                         order.reference, ', '.join(already_sold))
        # Only once the payment is durably committed — and only once, because
        # the is_settled guard above makes this branch unreachable on replays.
        transaction.on_commit(lambda: send_order_emails(order, already_sold))
        logger.info('Order %s paid', order.reference)
    elif status in bila.FAILURE_STATUSES:
        order.status = Order.Status.FAILED
        order.failure_reason = str(data.get('message') or 'Payment was not completed.')[:255]
        logger.info('Order %s failed: %s', order.reference, order.failure_reason)

    order.save()
    return order


def refresh_from_bila(order):
    """Poll Bila for the truth. Used by the status page and after a webhook ping.

    A refresh is read-only, so any failure just means "show the last state we
    know". The customer is looking at this page seconds after paying — it must
    never be the thing that 500s, whatever Bila or the network does.
    """
    if order.is_settled:
        return order
    try:
        data = bila.get_collection(order.reference)
    except bila.BilaError as exc:
        logger.warning('Could not refresh order %s: %s', order.reference, exc)
        return order
    except Exception:
        logger.exception('Unexpected failure refreshing order %s', order.reference)
        return order
    return apply_collection_status(order, data)


def _mark_items_sold(order):
    """One-of-a-kind pieces leave the catalogue once they are paid for.

    Returns the names of any that had already gone. A hold expires, so a very
    late PIN can still pay for a piece someone else bought; the money is real
    either way, so the shop has to be told to refund it.
    """
    item_ids = [line.item_id for line in order.items.all() if line.item_id]
    pieces = Item.objects.filter(id__in=item_ids)
    already_sold = list(pieces.filter(is_sold=True).values_list('name', flat=True))
    pieces.update(is_sold=True)
    return already_sold
