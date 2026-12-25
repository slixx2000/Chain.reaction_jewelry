import hashlib
import hmac
import json
import time
from decimal import Decimal
from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.utils import timezone
from django.test import TestCase, override_settings
from django.urls import reverse

from item.models import Category, Item
from orders import bila, services
from django.core.mail import EmailMultiAlternatives
from orders.emails import notify_seller, send_order_emails, send_receipt
from orders.models import Order, Review

SECRET = 'whsec_test'


class PhoneTests(TestCase):
    def test_normalises_local_and_international_forms(self):
        for raw in ['0977123456', '+260 977 123 456', '260977123456', '977123456']:
            self.assertEqual(bila.normalise_phone(raw), '260977123456', raw)

    def test_rejects_wrong_length(self):
        with self.assertRaises(ValueError):
            bila.normalise_phone('12345')

    def test_detects_operator(self):
        self.assertEqual(bila.detect_operator('260977123456'), 'airtel')
        self.assertEqual(bila.detect_operator('260967123456'), 'mtn')
        self.assertEqual(bila.detect_operator('260957123456'), 'zamtel')

    def test_unknown_prefix_is_rejected(self):
        with self.assertRaises(ValueError):
            bila.detect_operator('260217123456')


@override_settings(BILA_API_KEY='sk_test_x')
class BilaFailureTests(TestCase):
    """Only a definite "no" may be reported to a customer as not charged."""

    def failure(self, **mock):
        with patch('orders.bila.requests.request', **mock):
            with self.assertRaises(bila.BilaError) as caught:
                bila.get_collection('CR-X')
        return caught.exception

    def test_timeouts_and_server_errors_are_uncertain(self):
        broken = Mock(status_code=502, ok=False)
        garbled = Mock(status_code=200, ok=True)
        garbled.json.side_effect = ValueError
        for mock in ({'side_effect': requests.ReadTimeout()}, {'side_effect': requests.ConnectionError()},
                     {'return_value': broken}, {'return_value': garbled}):
            self.assertIsInstance(self.failure(**mock), bila.BilaUncertain, mock)

    def test_rejections_and_failed_connections_are_definite(self):
        rejected = Mock(status_code=400, ok=False)
        rejected.json.return_value = {'message': 'bad wallet'}
        for mock in ({'side_effect': requests.ConnectTimeout()}, {'return_value': rejected}):
            self.assertNotIsInstance(self.failure(**mock), bila.BilaUncertain, mock)


@override_settings(BILA_WEBHOOK_SECRET=SECRET)
class WebhookSignatureTests(TestCase):
    def sign(self, body, timestamp=None, secret=SECRET):
        timestamp = timestamp or int(time.time())
        digest = hmac.new(secret.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest()
        return str(timestamp), f'sha256={digest}'

    def test_valid_signature_passes(self):
        body = b'{"event":"collection.completed"}'
        timestamp, signature = self.sign(body)
        self.assertTrue(bila.verify_webhook(body, timestamp, signature))

    def test_tampered_body_fails(self):
        timestamp, signature = self.sign(b'{"amount":1}')
        self.assertFalse(bila.verify_webhook(b'{"amount":99999}', timestamp, signature))

    def test_wrong_secret_fails(self):
        body = b'{}'
        timestamp, signature = self.sign(body, secret='whsec_other')
        self.assertFalse(bila.verify_webhook(body, timestamp, signature))

    def test_replayed_old_timestamp_fails(self):
        body = b'{}'
        timestamp, signature = self.sign(body, timestamp=int(time.time()) - 3600)
        self.assertFalse(bila.verify_webhook(body, timestamp, signature))

    def test_missing_headers_fail(self):
        self.assertFalse(bila.verify_webhook(b'{}', None, None))


class OrderFlowTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user('seller', password='x')
        category = Category.objects.create(name='Rings')
        self.item = Item.objects.create(
            category=category, name='Gold Band', price=Decimal('150.50'), created_by=self.seller,
        )
        self.client.post(reverse('cart:add_to_cart', args=[self.item.id]))

    def checkout(self, **overrides):
        data = {
            'full_name': 'Ada Banda',
            'email': 'ada@example.com',
            'phone': '0977123456',
            'delivery_address': 'Plot 5, Lusaka',
        }
        data.update(overrides)
        return self.client.post(reverse('orders:checkout'), data)

    @patch('orders.services.bila.initiate_collection')
    def test_checkout_creates_pending_order_with_snapshot_prices(self, initiate):
        initiate.return_value = {'id': 'col_1', 'status': 'pending'}
        self.checkout()

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(order.total, Decimal('150.50'))
        self.assertEqual(order.phone, '260977123456')
        self.assertEqual(order.operator, 'airtel')

        line = order.items.get()
        self.assertEqual(line.price, Decimal('150.50'))

        # Price snapshot survives a later catalogue change.
        self.item.price = Decimal('999.00')
        self.item.save()
        line.refresh_from_db()
        self.assertEqual(line.price, Decimal('150.50'))

    @patch('orders.services.bila.initiate_collection')
    def test_total_is_recomputed_from_the_database(self, initiate):
        """A tampered session must not change what the customer is charged."""
        initiate.return_value = {'id': 'col_1', 'status': 'pending'}
        session = self.client.session
        session['cart_key'][str(self.item.id)]['quantity'] = 3
        session.save()

        self.checkout()
        self.assertEqual(Order.objects.get().total, Decimal('150.50'))
        self.assertEqual(initiate.call_args.kwargs['amount'], Decimal('150.50'))

    @patch('orders.services.bila.initiate_collection')
    def test_successful_payment_marks_item_sold_and_clears_bag(self, initiate):
        initiate.return_value = {'id': 'col_1', 'status': 'successful'}
        self.checkout()

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.PAID)
        self.assertIsNotNone(order.paid_at)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_sold)

        self.client.get(reverse('orders:status', args=[order.reference]))
        self.assertEqual(self.client.session.get('cart_key'), {})

    @patch('orders.services.bila.initiate_collection')
    def test_failed_payment_leaves_item_on_sale(self, initiate):
        initiate.return_value = {'id': 'col_1', 'status': 'failed', 'message': 'Insufficient funds'}
        self.checkout()

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.FAILED)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_sold)

    @patch('orders.services.bila.initiate_collection')
    def test_provider_outage_does_not_leave_a_silent_pending_order(self, initiate):
        initiate.side_effect = bila.BilaError('connection refused')
        self.checkout()

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.FAILED)
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_sold)

    @patch('orders.services.bila.get_collection', return_value={'status': 'successful'})
    @patch('orders.services.bila.initiate_collection', side_effect=bila.BilaUncertain('timed out'))
    def test_payment_after_a_timeout_is_still_recorded(self, initiate, get_collection):
        """The prompt can reach the phone even though Bila never answered us."""
        self.checkout()
        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.PENDING)

        self.client.get(reverse('orders:status', args=[order.reference]))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PAID)

    def stranger_checkout(self):
        stranger = self.client_class()
        stranger.post(reverse('cart:add_to_cart', args=[self.item.id]))
        return stranger.post(reverse('orders:checkout'), {
            'full_name': 'Ben Phiri', 'email': '', 'phone': '0967123456',
            'delivery_address': 'Kitwe',
        })

    @patch('orders.services.bila.initiate_collection', return_value={'id': 'c', 'status': 'pending'})
    def test_a_piece_being_paid_for_cannot_be_bought_by_someone_else(self, initiate):
        self.checkout()
        self.assertRedirects(self.stranger_checkout(), reverse('cart:cart_summary'))
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(initiate.call_count, 1)

    @patch('orders.services.bila.get_collection', return_value={'status': 'pending'})
    @patch('orders.services.bila.initiate_collection', return_value={'id': 'c', 'status': 'pending'})
    def test_checking_out_again_returns_to_the_open_payment(self, initiate, get_collection):
        self.checkout()
        response = self.checkout()
        self.assertRedirects(
            response, reverse('orders:status', args=[Order.objects.get().reference]))
        self.assertEqual(initiate.call_count, 1)

    @patch('orders.services.bila.initiate_collection')
    def test_a_failed_payment_frees_the_piece_at_once(self, initiate):
        initiate.return_value = {'id': 'c', 'status': 'failed'}
        self.checkout()
        initiate.return_value = {'id': 'c', 'status': 'pending'}
        self.stranger_checkout()
        self.assertEqual(Order.objects.count(), 2)

    @override_settings(ORDER_NOTIFY_EMAILS=['shop@example.com'])
    @patch('orders.services.bila.initiate_collection', return_value={'id': 'c', 'status': 'pending'})
    def test_a_late_payment_for_a_sold_piece_tells_the_shop_to_refund(self, initiate):
        self.checkout()
        first = Order.objects.get()
        Order.objects.update(created_at=timezone.now() - timezone.timedelta(
            minutes=services.HOLD_MINUTES + 1))
        self.stranger_checkout()  # The hold lapsed, so this is allowed.
        second = Order.objects.exclude(pk=first.pk).get()

        with self.captureOnCommitCallbacks(execute=True):
            services.apply_collection_status(second, {'status': 'successful'})
            services.apply_collection_status(first, {'status': 'successful'})

        first.refresh_from_db()
        self.assertEqual(first.status, Order.Status.PAID)  # Money really arrived.
        alerts = [m for m in mail.outbox if m.to == ['shop@example.com']]
        self.assertNotIn('REFUND', alerts[0].subject)
        self.assertIn('REFUND NEEDED', alerts[1].subject)
        self.assertIn('Gold Band', alerts[1].body)

    def test_checkout_blocks_an_already_sold_item(self):
        self.item.is_sold = True
        self.item.save()
        response = self.checkout()
        self.assertRedirects(response, reverse('cart:cart_summary'))
        self.assertFalse(Order.objects.exists())

    def test_bad_phone_number_is_rejected_before_an_order_exists(self):
        self.checkout(phone='12345')
        self.assertFalse(Order.objects.exists())

    @patch('orders.services.bila.initiate_collection')
    def test_another_visitor_cannot_read_the_order(self, initiate):
        initiate.return_value = {'id': 'col_1', 'status': 'pending'}
        self.checkout()
        order = Order.objects.get()

        stranger = self.client_class()
        self.assertEqual(
            stranger.get(reverse('orders:status', args=[order.reference])).status_code, 404
        )


class CheckoutMixin:
    """One paid-order checkout, with on_commit callbacks actually executed."""

    def setUp(self):
        seller = User.objects.create_user('seller', password='x')
        self.item = Item.objects.create(
            category=Category.objects.create(name='Rings'), name='Gold Band',
            price=Decimal('150.50'), created_by=seller,
        )
        self.client.post(reverse('cart:add_to_cart', args=[self.item.id]))

    def checkout(self, status='successful', email='ada@example.com'):
        with patch('orders.services.bila.initiate_collection', return_value={'id': 'c1', 'status': status}):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse('orders:checkout'), {
                    'full_name': 'Ada Banda', 'email': email,
                    'phone': '0977123456', 'delivery_address': 'Plot 5, Lusaka',
                })
        return Order.objects.get()

    def sent_to(self, address):
        return [m for m in mail.outbox if address in m.to]


@override_settings(ORDER_NOTIFY_EMAILS=[])
class ReceiptEmailTests(CheckoutMixin, TestCase):
    def test_receipt_is_sent_on_successful_payment(self):
        order = self.checkout()

        self.assertEqual(len(mail.outbox), 1)
        receipt = mail.outbox[0]
        self.assertEqual(receipt.to, ['ada@example.com'])
        self.assertIn(order.reference, receipt.subject)
        self.assertIn('Gold Band', receipt.body)
        self.assertIn('150.50', receipt.body)

    def test_receipt_has_a_html_alternative(self):
        self.checkout()
        html, mimetype = mail.outbox[0].alternatives[0]
        self.assertEqual(mimetype, 'text/html')
        self.assertIn('Gold Band', html)

    def test_buyers_are_told_who_pays_for_delivery(self):
        self.assertContains(self.client.get(reverse('orders:checkout')), 'you pay the driver')
        self.checkout()
        receipt = mail.outbox[0]
        self.assertIn('you pay the driver', receipt.body)
        self.assertIn('you pay the driver', receipt.alternatives[0][0])

    @override_settings(SITE_URL='https://shop.example')
    def test_receipt_links_to_the_public_order_url(self):
        order = self.checkout()
        self.assertIn(f'https://shop.example/orders/{order.reference}/', mail.outbox[0].body)

    def test_no_receipt_when_payment_fails(self):
        self.checkout(status='failed')
        self.assertEqual(len(mail.outbox), 0)

    def test_no_receipt_and_no_crash_when_no_email_given(self):
        order = self.checkout(email='')
        self.assertEqual(order.status, Order.Status.PAID)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_broken_mail_server_does_not_break_the_paid_order(self):
        with patch('orders.emails.EmailMultiAlternatives.send', side_effect=OSError('smtp down')):
            order = self.checkout()

        self.assertEqual(order.status, Order.Status.PAID)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_sold)


@override_settings(ORDER_NOTIFY_EMAILS=['shop@example.com'])
class SellerNotificationTests(CheckoutMixin, TestCase):
    def test_shop_is_alerted_with_what_to_pack_and_where(self):
        order = self.checkout()

        alert = self.sent_to('shop@example.com')[0]
        self.assertIn(order.reference, alert.subject)
        self.assertIn('150.50', alert.subject)
        self.assertIn('Gold Band', alert.body)
        self.assertIn('Plot 5, Lusaka', alert.body)
        self.assertIn('260977123456', alert.body)

    def test_reply_goes_to_the_customer(self):
        self.checkout()
        self.assertEqual(self.sent_to('shop@example.com')[0].reply_to, ['ada@example.com'])

    def test_customer_and_shop_both_get_exactly_one_email(self):
        self.checkout()
        self.assertEqual(len(self.sent_to('ada@example.com')), 1)
        self.assertEqual(len(self.sent_to('shop@example.com')), 1)

    def test_shop_is_alerted_even_when_the_customer_left_no_email(self):
        self.checkout(email='')
        self.assertEqual(len(self.sent_to('shop@example.com')), 1)
        self.assertIn('260977123456', self.sent_to('shop@example.com')[0].body)

    def test_a_failed_receipt_still_alerts_the_shop(self):
        # send_order_emails resolves each sender from module globals at call
        # time, so patching it here is what the dispatcher actually sees.
        with patch('orders.emails.send_receipt', side_effect=OSError('boom')):
            order = self.checkout()

        self.assertEqual(order.status, Order.Status.PAID)
        self.assertEqual(len(self.sent_to('shop@example.com')), 1)

    def test_no_alert_when_payment_fails(self):
        self.checkout(status='failed')
        self.assertEqual(mail.outbox, [])

    @override_settings(ORDER_NOTIFY_EMAILS=[])
    def test_unconfigured_recipient_does_not_break_the_order(self):
        order = self.checkout()
        self.assertEqual(order.status, Order.Status.PAID)
        self.assertEqual(len(self.sent_to('ada@example.com')), 1)


@override_settings(BILA_WEBHOOK_SECRET=SECRET)
class WebhookViewTests(TestCase):
    def setUp(self):
        seller = User.objects.create_user('seller', password='x')
        self.item = Item.objects.create(
            category=Category.objects.create(name='Rings'), name='Gold Band',
            price=Decimal('100.00'), created_by=seller,
        )
        self.order = Order.objects.create(
            full_name='Ada', phone='260977123456', operator='airtel',
            delivery_address='Lusaka', total=Decimal('100.00'),
        )
        self.order.items.create(item=self.item, name=self.item.name, price=self.item.price)

    def post(self, payload, sign=True):
        body = json.dumps(payload).encode()
        timestamp = str(int(time.time()))
        digest = hmac.new(SECRET.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest()
        return self.client.post(
            reverse('orders:bila_webhook'), data=body, content_type='application/json',
            headers={
                'x-bila-timestamp': timestamp,
                'x-bila-signature': f'sha256={digest}' if sign else 'sha256=deadbeef',
            },
        )

    @patch('orders.services.bila.get_collection')
    def test_unsigned_webhook_cannot_mark_an_order_paid(self, get_collection):
        get_collection.return_value = {'status': 'successful'}
        response = self.post({'data': {'reference': self.order.reference}}, sign=False)

        self.assertEqual(response.status_code, 401)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)
        get_collection.assert_not_called()

    @patch('orders.services.bila.get_collection')
    def test_signed_webhook_settles_the_order_from_the_api_not_the_body(self, get_collection):
        get_collection.return_value = {'status': 'successful'}
        # The body claims failure; Bila's API is the source of truth.
        response = self.post({'event': 'collection.failed', 'data': {'reference': self.order.reference, 'status': 'failed'}})

        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)

    @patch('orders.services.bila.get_collection')
    def test_live_webhook_body_without_reference_matches_by_collection_id(self, get_collection):
        # Live webhooks carry only Bila's ids, not our reference (seen 2026-08-17).
        self.order.bila_collection_id = 'cmsx3akvo012jqokyd0xuaiaq'
        self.order.save()
        get_collection.return_value = {'status': 'successful'}

        response = self.post({
            'id': 'cmsx3akvo012jqokyd0xuaiaq', 'amount': 300,
            'status': 'PROCESSING', 'transactionId': 'cmsx3akvj012hqokyegrin4qg',
        })

        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)

    @patch('orders.services.bila.get_collection')
    def test_replayed_webhook_is_idempotent(self, get_collection):
        get_collection.return_value = {'status': 'successful'}
        self.post({'data': {'reference': self.order.reference}})
        first = Order.objects.get(pk=self.order.pk).paid_at

        get_collection.return_value = {'status': 'failed'}
        self.post({'data': {'reference': self.order.reference}})

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)
        self.assertEqual(self.order.paid_at, first)

    @patch('orders.services.bila.get_collection')
    def test_status_page_survives_an_unexpected_provider_failure(self, get_collection):
        """The customer has just paid; this page must not 500 whatever Bila does."""
        get_collection.side_effect = RuntimeError('provider exploded')
        self.client.session.setdefault('order_refs', [])
        session = self.client.session
        session['order_refs'] = [self.order.reference]
        session.save()

        response = self.client.get(reverse('orders:status', args=[self.order.reference]))
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)

    @patch('orders.services.bila.get_collection')
    def test_unknown_reference_is_acknowledged_without_side_effects(self, get_collection):
        response = self.post({'data': {'reference': 'CR-DOESNOTEXIST'}})
        self.assertEqual(response.status_code, 200)
        get_collection.assert_not_called()


@override_settings(CRON_TOKEN='cron-secret')
class ReconcileTests(TestCase):
    """A missed webhook must not leave money received and unrecorded."""

    def setUp(self):
        seller = User.objects.create_user('seller', password='x')
        self.item = Item.objects.create(
            category=Category.objects.create(name='Rings'), name='Gold Band',
            price=Decimal('100.00'), created_by=seller,
        )
        self.order = Order.objects.create(
            full_name='Ada', phone='260977123456', operator='airtel',
            delivery_address='Lusaka', total=Decimal('100.00'),
        )
        self.order.items.create(item=self.item, name=self.item.name, price=self.item.price)
        # Age it past the two-minute grace period.
        Order.objects.filter(pk=self.order.pk).update(
            created_at=timezone.now() - timezone.timedelta(minutes=30))

    def post(self, token='cron-secret'):
        return self.client.post(reverse('orders:reconcile'), headers={'x-cron-token': token})

    @patch('orders.services.bila.get_collection')
    def test_missed_webhook_is_settled_and_stock_marked_sold(self, get_collection):
        get_collection.return_value = {'status': 'successful'}
        response = self.post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['settled'], 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_sold)

    @patch('orders.services.bila.get_collection')
    def test_bad_token_changes_nothing(self, get_collection):
        response = self.post(token='wrong')
        self.assertEqual(response.status_code, 403)
        get_collection.assert_not_called()

    @override_settings(CRON_TOKEN='')
    @patch('orders.services.bila.get_collection')
    def test_endpoint_is_off_when_no_token_is_configured(self, get_collection):
        self.assertEqual(self.post().status_code, 404)
        get_collection.assert_not_called()

    @patch('orders.services.bila.get_collection')
    def test_very_recent_orders_are_left_alone(self, get_collection):
        """The customer is probably still typing their PIN."""
        Order.objects.filter(pk=self.order.pk).update(created_at=timezone.now())
        self.assertEqual(self.post().json()['checked'], 0)
        get_collection.assert_not_called()

    @patch('orders.services.bila.get_collection')
    def test_management_command_settles_too(self, get_collection):
        get_collection.return_value = {'status': 'successful'}
        call_command('reconcile_orders', verbosity=0)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)


class ReplyToTests(TestCase):
    """DEFAULT_FROM_EMAIL is send-only on Resend, so replies must go elsewhere."""

    def setUp(self):
        seller = User.objects.create_user('seller', password='x')
        self.item = Item.objects.create(
            category=Category.objects.create(name='Rings'), name='Gold Band',
            price=Decimal('100.00'), created_by=seller,
        )
        self.order = Order.objects.create(
            full_name='Ada', email='ada@example.com', phone='260977123456',
            operator='airtel', delivery_address='Lusaka', total=Decimal('100.00'),
            status=Order.Status.PAID, paid_at=timezone.now(),
        )
        self.order.items.create(item=self.item, name=self.item.name, price=self.item.price)

    @override_settings(REPLY_TO_EMAIL='shaun@gmail.com',
                       DEFAULT_FROM_EMAIL='orders@chainreactionjewelry.site')
    def test_receipt_replies_go_to_the_readable_inbox(self):
        send_receipt(self.order)
        receipt = mail.outbox[0]
        self.assertEqual(receipt.from_email, 'orders@chainreactionjewelry.site')
        self.assertEqual(receipt.reply_to, ['shaun@gmail.com'])
        # The footer's mailto must not point at the send-only address either.
        self.assertIn('shaun@gmail.com', receipt.body)
        self.assertNotIn('mailto:orders@chainreactionjewelry.site', receipt.alternatives[0][0])

    @override_settings(REPLY_TO_EMAIL='', ORDER_NOTIFY_EMAILS=['shop@example.com'])
    def test_falls_back_to_the_notification_address(self):
        send_receipt(self.order)
        self.assertEqual(mail.outbox[0].reply_to, ['shop@example.com'])

    @override_settings(REPLY_TO_EMAIL='', ORDER_NOTIFY_EMAILS=[],
                       DEFAULT_FROM_EMAIL='orders@example.com')
    def test_falls_back_to_the_from_address_as_a_last_resort(self):
        send_receipt(self.order)
        self.assertEqual(mail.outbox[0].reply_to, ['orders@example.com'])

    @override_settings(REPLY_TO_EMAIL='shaun@gmail.com',
                       ORDER_NOTIFY_EMAILS=['shop@example.com'])
    def test_seller_alert_still_replies_to_the_customer(self):
        notify_seller(self.order)
        self.assertEqual(mail.outbox[0].reply_to, ['ada@example.com'])


class MailConnectionTests(TestCase):
    """A second SMTP connection is how the seller alert was lost in testing."""

    def setUp(self):
        seller = User.objects.create_user('seller', password='x')
        item = Item.objects.create(
            category=Category.objects.create(name='Rings'), name='Gold Band',
            price=Decimal('100.00'), created_by=seller,
        )
        self.order = Order.objects.create(
            full_name='Ada', email='ada@example.com', phone='260977123456',
            operator='airtel', delivery_address='Lusaka', total=Decimal('100.00'),
            status=Order.Status.PAID, paid_at=timezone.now(),
        )
        self.order.items.create(item=item, name=item.name, price=item.price)

    @override_settings(ORDER_NOTIFY_EMAILS=['shop@example.com'])
    def test_both_messages_share_one_connection(self):
        opened = []
        real_get_connection = mail.get_connection

        def counting(*args, **kwargs):
            conn = real_get_connection(*args, **kwargs)
            opened.append(conn)
            return conn

        with patch('orders.emails.get_connection', side_effect=counting):
            send_order_emails(self.order)

        self.assertEqual(len(opened), 1, 'should open exactly one connection')
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(ORDER_NOTIFY_EMAILS=['shop@example.com'])
    def test_a_transient_failure_is_retried_once(self):
        calls = {'n': 0}
        real_send = EmailMultiAlternatives.send

        def flaky(self, *args, **kwargs):
            calls['n'] += 1
            if calls['n'] == 1:
                raise TimeoutError('timed out')
            return real_send(self, *args, **kwargs)

        with patch.object(EmailMultiAlternatives, 'send', flaky):
            send_order_emails(self.order)

        # First attempt failed, retry succeeded, then the seller alert sent.
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(ORDER_NOTIFY_EMAILS=['shop@example.com'])
    def test_an_unopenable_connection_still_sends(self):
        with patch('orders.emails.get_connection', side_effect=OSError('no route')):
            send_order_emails(self.order)
        self.assertEqual(len(mail.outbox), 2)


class ReviewTests(TestCase):
    def setUp(self):
        self.order = Order.objects.create(
            full_name='Thandi Banda', phone='260977123456', operator='airtel',
            delivery_address='Lusaka', total=Decimal('100.00'),
            status=Order.Status.PAID, paid_at=timezone.now())

    def send(self, **data):
        return self.client.post(self.order.review_path, {'rating': 4, 'comment': 'Lovely', 'name': 'Thandi', **data})

    @override_settings(ORDER_NOTIFY_EMAILS=['shop@example.com'])
    def test_a_review_waits_for_approval_then_shows(self):
        # A fresh client: the link must work for a guest on another device.
        self.assertContains(self.client.get(self.order.review_path), 'value="Thandi"')
        self.assertRedirects(self.send(), self.order.review_path)
        self.assertIn('4-star', mail.outbox[0].subject)
        self.assertNotContains(self.client.get(reverse('core:index')), 'Lovely')

        Review.objects.update(is_approved=True)
        item = Item.objects.create(category=Category.objects.create(name='Rings'), name='Band', price=1)
        for url in (reverse('core:index'), item.get_absolute_url()):
            self.assertContains(self.client.get(url), 'Lovely')
            self.assertContains(self.client.get(url), 'from 1 paid order')

    def test_one_review_per_order(self):
        self.send()
        self.send(comment='Changed my mind')
        self.assertEqual(Review.objects.get().comment, 'Lovely')

    def test_only_a_signed_link_to_a_paid_order_works(self):
        forged = reverse('orders:review', args=[f'{self.order.reference}:forged'])
        self.assertEqual(self.client.get(forged).status_code, 404)
        Order.objects.update(status=Order.Status.PENDING)
        self.assertEqual(self.send().status_code, 404)
        self.assertFalse(Review.objects.exists())

    def test_rating_must_be_one_to_five(self):
        for rating in ('', 0, 6, 'x'):
            self.assertEqual(self.send(rating=rating).status_code, 200)
        self.assertFalse(Review.objects.exists())

    def test_admin_offers_the_link_and_shows_reviews(self):
        self.send()
        self.client.force_login(User.objects.create_superuser('owner'))
        page = self.client.get(reverse('admin:orders_order_change', args=[self.order.pk]))
        self.assertContains(page, 'https://wa.me/260977123456')
        self.assertContains(self.client.get(reverse('admin:orders_review_changelist')), 'Lovely')
        change = reverse('admin:orders_review_change', args=[Review.objects.get().pk])
        self.assertContains(self.client.get(change), 'Show on the site')
