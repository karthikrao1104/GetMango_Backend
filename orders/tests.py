import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core import mail
from django.core.management import call_command
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Address, User
from cart.models import Cart, CartItem
from catalog.models import MangoVariety, Pack, ServiceablePincode, StoreSettings
from core.validators import normalize_email_address
from orders.models import CODStatus, Order, OrderStaffNote, OrderStatus
from orders.services import (
    OrderServiceError,
    advance_order_status,
    cancel_order,
    compute_quote,
    confirm_order,
    log_no_answer,
    mark_delivery_failed,
    place_cod_order,
    record_cod_collection,
    restock_failed_delivery,
    schedule_callback,
)


def _csrf_client() -> tuple[Client, str]:
    client = Client(enforce_csrf_checks=True)
    res = client.get('/api/v1/auth/csrf/')
    token = res.json()['csrfToken']
    return client, token


@override_settings(RATE_LIMIT_ENABLED=False, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class GetMangoAPITests(TestCase):
    def setUp(self):
        self.store = StoreSettings.objects.create(
            pk=1,
            ordering_open=True,
            show_sample_notice=True,
        )
        self.variety = MangoVariety.objects.create(
            slug='banganapalli',
            name='Banganapalli',
            description='Test golden mango variety.',
            is_available=True,
            is_archived=False,
        )
        self.pack_2kg = Pack.objects.create(
            sku='TEST-BGP-2KG',
            variety=self.variety,
            label='2 kg box',
            weight_grams=2000,
            price_paise=28000,
            available_stock=10,
            max_per_order=8,
        )
        self.pack_5kg = Pack.objects.create(
            sku='TEST-BGP-5KG',
            variety=self.variety,
            label='5 kg box',
            weight_grams=5000,
            price_paise=60000,
            available_stock=10,
            max_per_order=8,
        )
        self.pincode = ServiceablePincode.objects.create(
            pincode='500001',
            city='Hyderabad',
            state='Telangana',
            delivery_fee_paise=5000,
            is_active=True,
        )

    def _valid_delivery(self, **overrides):
        data = {
            'recipient_name': 'Ravi Kumar',
            'phone': '+91 98765 43210',
            'address_line1': '12-4-56 Jubilee Street',
            'locality': 'Abids',
            'landmark': 'Clock Tower',
            'city': 'Hyderabad',
            'state': 'Telangana',
            'pincode': '500001',
            'delivery_note': 'Call before arrival',
        }
        data.update(overrides)
        return data

    # --- Health & CSRF ---
    def test_health_endpoints_disclose_no_config(self):
        live = self.client.get('/api/v1/health/live/')
        ready = self.client.get('/api/v1/health/ready/')
        self.assertEqual(live.json(), {'status': 'ok'})
        self.assertEqual(ready.json(), {'status': 'ok'})

    def test_csrf_rejection_on_unsafe_endpoints(self):
        client = Client(enforce_csrf_checks=True)
        res = client.post(
            '/api/v1/auth/login/',
            data={'email': 'nobody@example.com', 'password': 'wrongpassword'},
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 403)

    # --- Accounts: one email, one account ---
    def test_email_normalization_preserves_dots_and_plus_tags(self):
        self.assertEqual(
            normalize_email_address('  Asha.Rao+Mango@Example.COM  '),
            'asha.rao+mango@example.com',
        )

    def test_duplicate_email_case_and_whitespace_rejected_safely(self):
        client, csrf = _csrf_client()
        r1 = client.post(
            '/api/v1/auth/register/',
            data={
                'full_name': 'Asha Rao',
                'email': 'Asha.Rao+1@Example.com',
                'password': 'MangoHarvest!2026',
                'password_confirm': 'MangoHarvest!2026',
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r1.json()['user']['email'], 'asha.rao+1@example.com')

        # Logout and attempt duplicate signup with different case & whitespace
        csrf = r1.json()['csrfToken']
        client.post('/api/v1/auth/logout/', data={}, content_type='application/json', HTTP_X_CSRFTOKEN=csrf)
        csrf = client.get('/api/v1/auth/csrf/').json()['csrfToken']

        r2 = client.post(
            '/api/v1/auth/register/',
            data={
                'full_name': 'Attacker',
                'email': '  ASHA.RAO+1@EXAMPLE.COM  ',
                'password': 'DifferentPassword!999',
                'password_confirm': 'DifferentPassword!999',
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(r2.status_code, 400)
        self.assertEqual(User.objects.count(), 1)
        # Original password still intact and not logged in
        me = client.get('/api/v1/auth/me/')
        self.assertEqual(me.status_code, 403)
        original = User.objects.get(email='asha.rao+1@example.com')
        self.assertTrue(original.check_password('MangoHarvest!2026'))

    def test_password_reset_generic_response_and_single_use(self):
        user = User.objects.create_user(email='buyer@example.com', password='OldPassword!123', full_name='Buyer')
        client, csrf = _csrf_client()

        # Unknown email gets identical generic response
        r_unknown = client.post(
            '/api/v1/auth/password-reset/',
            data={'email': 'missing@example.com'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        r_known = client.post(
            '/api/v1/auth/password-reset/',
            data={'email': '  BUYER@example.com '},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(r_unknown.status_code, 200)
        self.assertEqual(r_known.status_code, 200)
        self.assertEqual(r_unknown.json()['detail'], r_known.json()['detail'])
        self.assertEqual(len(mail.outbox), 1)

        match = re.search(r'uid=([^&\s]+)&token=([^\s]+)', mail.outbox[0].body)
        self.assertIsNotNone(match)
        uid, token = match.group(1), match.group(2)

        confirm_1 = client.post(
            '/api/v1/auth/password-reset/confirm/',
            data={
                'uid': uid,
                'token': token,
                'new_password': 'NewStrongPassword!456',
                'new_password_confirm': 'NewStrongPassword!456',
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(confirm_1.status_code, 200)

        # Single-use token fails second attempt
        confirm_2 = client.post(
            '/api/v1/auth/password-reset/confirm/',
            data={
                'uid': uid,
                'token': token,
                'new_password': 'AnotherPassword!789',
                'new_password_confirm': 'AnotherPassword!789',
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(confirm_2.status_code, 400)
        user.refresh_from_db()
        self.assertTrue(user.check_password('NewStrongPassword!456'))

    # --- Quote acceptance case & validation ---
    def test_exact_quote_acceptance_case(self):
        client, csrf = _csrf_client()
        res = client.post(
            '/api/v1/checkout/quote/',
            data={
                'pincode': '500001',
                'items': [
                    {'pack_id': self.pack_5kg.id, 'quantity': 2},
                    {'pack_id': self.pack_2kg.id, 'quantity': 1},
                ],
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(res.status_code, 200)
        q = res.json()
        self.assertEqual(q['total_boxes'], 3)
        self.assertEqual(q['total_weight_grams'], 12000)
        self.assertEqual(q['total_weight_display'], '12 kg')
        self.assertEqual(q['estimated_subtotal_paise'], 148000)
        self.assertEqual(q['delivery_fee_paise'], 5000)
        self.assertEqual(q['estimated_total_paise'], 153000)
        self.assertEqual(q['payment_method'], 'COD')
        self.assertTrue(q['nothing_to_pay_now'])

    def test_rejects_tampered_prices_invalid_pin_and_duplicate_pack_bypass(self):
        client, csrf = _csrf_client()

        tampered = client.post(
            '/api/v1/checkout/quote/',
            data={
                'pincode': '500001',
                'estimated_total_paise': 100,
                'items': [{'pack_id': self.pack_2kg.id, 'quantity': 1}],
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(tampered.status_code, 400)
        self.assertEqual(tampered.json()['code'], 'tampered_fields')

        unknown_pin = client.post(
            '/api/v1/checkout/quote/',
            data={
                'pincode': '999999',
                'items': [{'pack_id': self.pack_2kg.id, 'quantity': 1}],
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(unknown_pin.status_code, 400)
        self.assertEqual(unknown_pin.json()['code'], 'unserviceable_pincode')

        # Duplicate pack_ids combined exceed max_per_order (8)
        dup_bypass = client.post(
            '/api/v1/checkout/quote/',
            data={
                'pincode': '500001',
                'items': [
                    {'pack_id': self.pack_2kg.id, 'quantity': 5},
                    {'pack_id': self.pack_2kg.id, 'quantity': 4},
                ],
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(dup_bypass.status_code, 409)
        self.assertEqual(dup_bypass.json()['code'], 'exceeds_limit')

        # Fractional quantity rejected
        frac = client.post(
            '/api/v1/checkout/quote/',
            data={
                'pincode': '500001',
                'items': [{'pack_id': self.pack_2kg.id, 'quantity': 1.5}],
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(frac.status_code, 400)

    def test_price_change_requires_reconfirmation_and_closed_ordering_blocks_quote(self):
        user = User.objects.create_user(email='price@example.com', password='Password!1234', full_name='Price Check')
        quote = compute_quote(items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}], pincode='500001')

        # Owner updates price before customer places order
        self.pack_5kg.price_paise = 65000
        self.pack_5kg.save()

        with self.assertRaises(OrderServiceError) as ctx:
            place_cod_order(
                user=user,
                idempotency_key='key-price-change-1',
                items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}],
                delivery=self._valid_delivery(),
                quote_token=quote['quote_token'],
            )
        self.assertEqual(ctx.exception.code, 'price_changed')
        self.assertEqual(ctx.exception.extra['quote']['estimated_subtotal_paise'], 65000)

        # Closed ordering rejects quotes
        self.store.ordering_open = False
        self.store.save()
        with self.assertRaises(OrderServiceError) as ctx2:
            compute_quote(items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}], pincode='500001')
        self.assertEqual(ctx2.exception.code, 'ordering_closed')

    # --- Guest cart merge idempotency & Buy now isolation ---
    def test_guest_cart_merge_is_idempotent_and_buy_now_preserves_cart(self):
        user = User.objects.create_user(email='cart@example.com', password='Password!1234', full_name='Cart User')
        client, csrf = _csrf_client()
        login_res = client.post(
            '/api/v1/auth/login/',
            data={'email': 'cart@example.com', 'password': 'Password!1234'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        csrf = login_res.json()['csrfToken']

        # Merge twice with same merge_id -> quantity added ONLY once
        payload = {'merge_id': 'merge-abc-1', 'items': [{'pack_id': self.pack_2kg.id, 'quantity': 2}]}
        m1 = client.post('/api/v1/cart/merge/', data=payload, content_type='application/json', HTTP_X_CSRFTOKEN=csrf)
        m2 = client.post('/api/v1/cart/merge/', data=payload, content_type='application/json', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(m1.status_code, 200)
        self.assertEqual(m2.json()['total_boxes'], 2)
        self.assertTrue(m2.json()['already_merged'])

        # Buy now pack_5kg with clear_from_cart=False preserves pack_2kg in cart
        quote = compute_quote(items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}], pincode='500001')
        place_cod_order(
            user=user,
            idempotency_key='buy-now-1',
            items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}],
            delivery=self._valid_delivery(),
            quote_token=quote['quote_token'],
            clear_from_cart=False,
        )
        self.assertEqual(CartItem.objects.get(cart__user=user, pack=self.pack_2kg).quantity, 2)

    # --- Idempotency, recovery, rollback, email failure tolerance ---
    def test_order_idempotency_conflict_recovery_and_snapshot_immutability(self):
        user = User.objects.create_user(email='idem@example.com', password='Password!1234', full_name='Idem User')
        items = [{'pack_id': self.pack_5kg.id, 'quantity': 2}, {'pack_id': self.pack_2kg.id, 'quantity': 1}]
        quote = compute_quote(items=items, pincode='500001')

        o1, replayed1 = place_cod_order(
            user=user,
            idempotency_key='chk-100',
            items=items,
            delivery=self._valid_delivery(),
            quote_token=quote['quote_token'],
        )
        self.assertFalse(replayed1)
        self.pack_5kg.refresh_from_db()
        self.pack_2kg.refresh_from_db()
        self.assertEqual(self.pack_5kg.available_stock, 8)
        self.assertEqual(self.pack_2kg.available_stock, 9)

        # Replay identical key & payload -> same order, no second stock decrement
        o2, replayed2 = place_cod_order(
            user=user,
            idempotency_key='chk-100',
            items=items,
            delivery=self._valid_delivery(),
            quote_token=quote['quote_token'],
        )
        self.assertTrue(replayed2)
        self.assertEqual(o1.pk, o2.pk)
        self.pack_5kg.refresh_from_db()
        self.assertEqual(self.pack_5kg.available_stock, 8)

        # Reuse same key with different payload -> conflict
        with self.assertRaises(OrderServiceError) as ctx:
            place_cod_order(
                user=user,
                idempotency_key='chk-100',
                items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}],
                delivery=self._valid_delivery(),
                quote_token=quote['quote_token'],
            )
        self.assertEqual(ctx.exception.code, 'idempotency_conflict')

        # Edit variety & pack price after ordering -> saved order snapshot remains unchanged
        self.variety.name = 'Renamed Variety'
        self.variety.save()
        self.pack_5kg.price_paise = 99900
        self.pack_5kg.save()

        snap = o1.items.get(sku='TEST-BGP-5KG')
        self.assertEqual(snap.variety_name, 'Banganapalli')
        self.assertEqual(snap.unit_price_paise, 60000)
        self.assertEqual(o1.estimated_total_paise, 153000)

    def test_rollback_on_forced_failure_and_email_failure_does_not_lose_order(self):
        user = User.objects.create_user(email='tx@example.com', password='Password!1234', full_name='Tx User')
        items = [{'pack_id': self.pack_5kg.id, 'quantity': 2}]
        quote = compute_quote(items=items, pincode='500001')

        with patch('orders.services.OrderItem.objects.create', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                place_cod_order(
                    user=user,
                    idempotency_key='chk-fail',
                    items=items,
                    delivery=self._valid_delivery(),
                    quote_token=quote['quote_token'],
                )
        self.pack_5kg.refresh_from_db()
        self.assertEqual(self.pack_5kg.available_stock, 10)
        self.assertEqual(Order.objects.count(), 0)

        # Simulated email error after commit still preserves saved order
        with self.captureOnCommitCallbacks(execute=True):
            with self.settings(OWNER_ALERT_EMAILS=['owner@example.com']):
                with patch('orders.services.send_mail', side_effect=RuntimeError('smtp down')):
                    order, _ = place_cod_order(
                        user=user,
                        idempotency_key='chk-email-down',
                        items=items,
                        delivery=self._valid_delivery(),
                        quote_token=quote['quote_token'],
                    )
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())

    # --- Access isolation & owner workflow ---
    def test_cross_customer_and_non_staff_isolation(self):
        alice = User.objects.create_user(email='alice@example.com', password='Password!1234', full_name='Alice')
        bob = User.objects.create_user(email='bob@example.com', password='Password!1234', full_name='Bob')
        addr = Address.objects.create(
            user=alice,
            recipient_name='Alice',
            phone='+919876543210',
            address_line1='10 Main Road',
            locality='Center',
            city='Hyderabad',
            state='Telangana',
            pincode='500001',
            is_default=True,
        )
        q = compute_quote(items=[{'pack_id': self.pack_2kg.id, 'quantity': 1}], pincode='500001')
        order, _ = place_cod_order(
            user=alice,
            idempotency_key='alice-1',
            items=[{'pack_id': self.pack_2kg.id, 'quantity': 1}],
            delivery=self._valid_delivery(recipient_name='Alice'),
            quote_token=q['quote_token'],
        )

        client, csrf = _csrf_client()
        client.force_login(bob)
        self.assertEqual(client.get(f'/api/v1/orders/{order.reference}/').status_code, 404)
        self.assertEqual(
            client.post(f'/api/v1/orders/{order.reference}/cancel/', data={}, content_type='application/json', HTTP_X_CSRFTOKEN=csrf).status_code,
            404,
        )
        self.assertEqual(client.get(f'/api/v1/account/addresses/{addr.pk}/').status_code, 404)
        # Non-staff blocked from owner call queue
        queue_res = client.get('/admin/orders/order/call-queue/')
        self.assertIn(queue_res.status_code, (302, 403))

    def test_owner_workflow_private_notes_cod_collection_and_single_restock(self):
        owner = User.objects.create_superuser(email='owner@example.com', password='OwnerPassword!123', full_name='Owner')
        buyer = User.objects.create_user(email='buyer2@example.com', password='Password!1234', full_name='Buyer Two')
        q = compute_quote(items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}], pincode='500001')
        order, _ = place_cod_order(
            user=buyer,
            idempotency_key='wf-1',
            items=[{'pack_id': self.pack_5kg.id, 'quantity': 1}],
            delivery=self._valid_delivery(),
            quote_token=q['quote_token'],
        )

        # Log no answer keeps order in AWAITING_CALL
        order = log_no_answer(order_id=order.pk, actor=owner, note='Busy tone')
        self.assertEqual(order.status, OrderStatus.AWAITING_CALL)
        self.assertEqual(order.call_attempts, 1)

        order = schedule_callback(order_id=order.pk, actor=owner, callback_at=timezone.now() + timedelta(hours=2))
        self.assertIsNotNone(order.next_callback_at)

        # Changing agreed total requires reason + buyer_agreed=True
        with self.assertRaises(OrderServiceError):
            confirm_order(order_id=order.pk, actor=owner, agreed_total_paise=62000, price_change_reason='', buyer_agreed=True)
        with self.assertRaises(OrderServiceError):
            confirm_order(order_id=order.pk, actor=owner, agreed_total_paise=62000, price_change_reason='Extra box', buyer_agreed=False)

        order = confirm_order(
            order_id=order.pk,
            actor=owner,
            agreed_total_paise=62000,
            price_change_reason='PRIVATE STAFF REASON XYZ',
            buyer_agreed=True,
        )
        self.assertEqual(order.status, OrderStatus.CONFIRMED)
        self.assertEqual(order.agreed_total_paise, 62000)

        # Customer API must NOT expose private staff notes or price_change_reason
        client = Client()
        client.force_login(buyer)
        detail = client.get(f'/api/v1/orders/{order.reference}/').json()
        self.assertEqual(detail['agreed_total_paise'], 62000)
        self.assertNotIn('price_change_reason', detail)
        self.assertNotIn('call_attempts', detail)
        self.assertNotIn('PRIVATE STAFF REASON XYZ', str(detail))

        # Customer can no longer cancel after confirmation
        with self.assertRaises(OrderServiceError):
            cancel_order(order_id=order.pk, actor=buyer, by_customer=True)

        # Cannot skip straight from CONFIRMED to DELIVERED
        with self.assertRaises(OrderServiceError):
            advance_order_status(order_id=order.pk, actor=owner, new_status=OrderStatus.DELIVERED)

        order = advance_order_status(order_id=order.pk, actor=owner, new_status=OrderStatus.PACKED)
        order = advance_order_status(order_id=order.pk, actor=owner, new_status=OrderStatus.OUT_FOR_DELIVERY)
        order = advance_order_status(order_id=order.pk, actor=owner, new_status=OrderStatus.DELIVERED)
        # Delivery alone does NOT mark COD collected
        self.assertEqual(order.cod_status, CODStatus.UNCOLLECTED)

        order = record_cod_collection(order_id=order.pk, actor=owner, amount_paise=62000, note='Cash received')
        self.assertEqual(order.cod_status, CODStatus.COLLECTED)
        # Double collection rejected
        with self.assertRaises(OrderServiceError):
            record_cod_collection(order_id=order.pk, actor=owner, amount_paise=62000)

        # Failed delivery does NOT auto-restock perishable mangoes
        q2 = compute_quote(items=[{'pack_id': self.pack_2kg.id, 'quantity': 2}], pincode='500001')
        order2, _ = place_cod_order(
            user=buyer,
            idempotency_key='wf-failed',
            items=[{'pack_id': self.pack_2kg.id, 'quantity': 2}],
            delivery=self._valid_delivery(),
            quote_token=q2['quote_token'],
        )
        confirm_order(order_id=order2.pk, actor=owner)
        advance_order_status(order_id=order2.pk, actor=owner, new_status=OrderStatus.PACKED)
        advance_order_status(order_id=order2.pk, actor=owner, new_status=OrderStatus.OUT_FOR_DELIVERY)
        order2 = mark_delivery_failed(order_id=order2.pk, actor=owner, reason='Buyer out of town')
        self.pack_2kg.refresh_from_db()
        self.assertEqual(self.pack_2kg.available_stock, 8)
        self.assertFalse(order2.stock_restored)

        # Manual restock restores stock ONCE
        restock_failed_delivery(order_id=order2.pk, actor=owner, reason='Boxes returned intact')
        self.pack_2kg.refresh_from_db()
        self.assertEqual(self.pack_2kg.available_stock, 10)
        with self.assertRaises(OrderServiceError):
            restock_failed_delivery(order_id=order2.pk, actor=owner, reason='Try again')

        # Staff cancellation restores stock ONCE even if repeated
        q3 = compute_quote(items=[{'pack_id': self.pack_2kg.id, 'quantity': 1}], pincode='500001')
        order3, _ = place_cod_order(
            user=buyer,
            idempotency_key='wf-cancel',
            items=[{'pack_id': self.pack_2kg.id, 'quantity': 1}],
            delivery=self._valid_delivery(),
            quote_token=q3['quote_token'],
        )
        self.pack_2kg.refresh_from_db()
        self.assertEqual(self.pack_2kg.available_stock, 9)
        cancel_order(order_id=order3.pk, actor=owner, by_customer=False, reason='Buyer requested cancel')
        self.pack_2kg.refresh_from_db()
        self.assertEqual(self.pack_2kg.available_stock, 10)
        with self.assertRaises(OrderServiceError):
            cancel_order(order_id=order3.pk, actor=owner, by_customer=False, reason='Repeat')
        self.pack_2kg.refresh_from_db()
        self.assertEqual(self.pack_2kg.available_stock, 10)

    def test_seed_demo_refuses_production_mode(self):
        with self.settings(IS_PRODUCTION=True):
            with self.assertRaises(Exception):
                call_command('seed_demo')


@override_settings(RATE_LIMIT_ENABLED=False, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class GetMangoConcurrencyTests(TransactionTestCase):
    """Run concurrency checks natively on PostgreSQL (skipped automatically only if SQLite locks threads)."""

    def setUp(self):
        StoreSettings.objects.create(pk=1, ordering_open=True)
        self.variety = MangoVariety.objects.create(slug='race-mango', name='Race Mango', description='Test')
        self.last_pack = Pack.objects.create(
            sku='RACE-LAST-1',
            variety=self.variety,
            label='5 kg box',
            weight_grams=5000,
            price_paise=60000,
            available_stock=1,
        )
        ServiceablePincode.objects.create(
            pincode='500001',
            city='Hyderabad',
            state='Telangana',
            delivery_fee_paise=5000,
            is_active=True,
        )
        self.owner = User.objects.create_superuser(email='race-owner@example.com', password='OwnerPassword!123', full_name='Owner')
        self.buyer1 = User.objects.create_user(email='race1@example.com', password='Password!1234', full_name='Race One')
        self.buyer2 = User.objects.create_user(email='race2@example.com', password='Password!1234', full_name='Race Two')

    def _delivery(self):
        return {
            'recipient_name': 'Buyer',
            'phone': '+919876543210',
            'address_line1': '1 Street',
            'locality': 'Area',
            'landmark': '',
            'city': 'Hyderabad',
            'state': 'Telangana',
            'pincode': '500001',
            'delivery_note': '',
        }

    def test_concurrent_last_pack_purchase_and_signup_and_cancel_vs_confirm(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Row-level concurrency test requires PostgreSQL (run with DATABASE_URL=postgresql://...).')

        # 1. Two buyers racing for the last pack -> exactly one succeeds
        q = compute_quote(items=[{'pack_id': self.last_pack.id, 'quantity': 1}], pincode='500001')

        def attempt_buy(user, key):
            close_old_connections()
            try:
                order, _ = place_cod_order(
                    user=user,
                    idempotency_key=key,
                    items=[{'pack_id': self.last_pack.id, 'quantity': 1}],
                    delivery=self._delivery(),
                    quote_token=q['quote_token'],
                )
                return ('ok', order.pk)
            except OrderServiceError as exc:
                return ('err', exc.code)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(attempt_buy, self.buyer1, 'race-buy-1')
            f2 = pool.submit(attempt_buy, self.buyer2, 'race-buy-2')
            results = [f1.result(), f2.result()]

        oks = [r for r in results if r[0] == 'ok']
        errs = [r for r in results if r[0] == 'err']
        self.assertEqual(len(oks), 1, f'Expected exactly one buyer to win last pack, got {results}')
        self.assertEqual(len(errs), 1)
        self.last_pack.refresh_from_db()
        self.assertEqual(self.last_pack.available_stock, 0)

        # 2. Simultaneous signup with same email (different case/space) -> 1 account only
        def attempt_register(email):
            close_old_connections()
            try:
                c, csrf = _csrf_client()
                res = c.post(
                    '/api/v1/auth/register/',
                    data={
                        'full_name': 'Same Person',
                        'email': email,
                        'password': 'UniquePassword!987',
                        'password_confirm': 'UniquePassword!987',
                    },
                    content_type='application/json',
                    HTTP_X_CSRFTOKEN=csrf,
                )
                return res.status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(attempt_register, 'Twin@Example.COM')
            f2 = pool.submit(attempt_register, '  twin@example.com  ')
            statuses = sorted([f1.result(), f2.result()])
        self.assertEqual(statuses, [201, 400])
        self.assertEqual(User.objects.filter(email='twin@example.com').count(), 1)

        # 3. Cancel racing with Confirm on the winning order -> exactly one wins, stock consistent
        winning_order_id = oks[0][1]

        def try_confirm():
            close_old_connections()
            try:
                confirm_order(order_id=winning_order_id, actor=self.owner)
                return 'confirmed'
            except OrderServiceError:
                return 'conflict'
            finally:
                close_old_connections()

        def try_cancel():
            close_old_connections()
            try:
                cancel_order(order_id=winning_order_id, actor=self.owner, by_customer=False, reason='Race cancel')
                return 'cancelled'
            except OrderServiceError:
                return 'conflict'
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            fc = pool.submit(try_confirm)
            fx = pool.submit(try_cancel)
            outcomes = sorted([fc.result(), fx.result()])
        self.assertEqual(len([o for o in outcomes if o != 'conflict']), 1, f'Outcomes: {outcomes}')
        self.last_pack.refresh_from_db()
        winning_order = Order.objects.get(pk=winning_order_id)
        if winning_order.status == OrderStatus.CANCELLED:
            self.assertEqual(self.last_pack.available_stock, 1)
            self.assertTrue(winning_order.stock_restored)
        else:
            self.assertEqual(winning_order.status, OrderStatus.CONFIRMED)
            self.assertEqual(self.last_pack.available_stock, 0)
            self.assertFalse(winning_order.stock_restored)
