from django.test import Client, TestCase, override_settings

from accounts.models import User, UserRole
from catalog.models import MangoVariety, Pack, ServiceablePincode, StoreSettings
from orders.services import compute_quote, place_cod_order


def _csrf_client():
    c = Client(enforce_csrf_checks=True)
    token = c.get('/api/v1/auth/csrf/').json()['csrfToken']
    return c, token


@override_settings(RATE_LIMIT_ENABLED=False, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class ManageConsoleAPITests(TestCase):
    def setUp(self):
        StoreSettings.objects.create(pk=1, ordering_open=True)
        self.admin = User.objects.create_superuser(
            email='admin@example.com',
            password='AdminStrongPassword!123',
            full_name='Super Admin',
        )
        self.customer = User.objects.create_user(
            email='cust@example.com',
            password='CustomerPassword!123',
            full_name='Customer One',
        )
        self.variety = MangoVariety.objects.create(slug='banganapalli', name='Banganapalli', description='Test')
        self.pack = Pack.objects.create(
            sku='MGMT-5KG',
            variety=self.variety,
            label='5 kg box',
            weight_grams=5000,
            price_paise=60000,
            available_stock=6,
        )
        ServiceablePincode.objects.create(
            pincode='500001',
            city='Hyderabad',
            state='Telangana',
            delivery_fee_paise=5000,
            is_active=True,
        )
        q = compute_quote(items=[{'pack_id': self.pack.id, 'quantity': 1}], pincode='500001')
        self.order, _ = place_cod_order(
            user=self.customer,
            idempotency_key='mgmt-ord-1',
            items=[{'pack_id': self.pack.id, 'quantity': 1}],
            delivery={
                'recipient_name': 'Customer One',
                'phone': '+919876543210',
                'address_line1': '10 Farm Road',
                'locality': 'Abids',
                'landmark': '',
                'city': 'Hyderabad',
                'state': 'Telangana',
                'pincode': '500001',
                'delivery_note': '',
            },
            quote_token=q['quote_token'],
        )

    def test_unified_login_and_role_gated_console_endpoints(self):
        # 1. Anonymous blocked from console
        anon = Client()
        self.assertEqual(anon.get('/api/v1/manage/overview/').status_code, 403)
        self.assertEqual(anon.get('/api/v1/manage/team/').status_code, 403)

        # 2. Customer logs in on SAME /api/v1/auth/login/ -> CUSTOMER role, blocked from /manage/
        c_client, c_csrf = _csrf_client()
        c_login = c_client.post(
            '/api/v1/auth/login/',
            data={'email': 'cust@example.com', 'password': 'CustomerPassword!123'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=c_csrf,
        )
        self.assertEqual(c_login.status_code, 200)
        self.assertEqual(c_login.json()['user']['role'], UserRole.CUSTOMER)
        self.assertFalse(c_login.json()['user']['permissions']['can_access_console'])
        self.assertEqual(c_client.get('/api/v1/manage/overview/').status_code, 403)
        self.assertEqual(c_client.get('/api/v1/manage/orders/').status_code, 403)
        self.assertEqual(c_client.get('/api/v1/manage/team/').status_code, 403)

        # 3. Super Admin logs in on SAME /api/v1/auth/login/ -> ADMIN role, full console access
        a_client, a_csrf = _csrf_client()
        a_login = a_client.post(
            '/api/v1/auth/login/',
            data={'email': 'admin@example.com', 'password': 'AdminStrongPassword!123'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=a_csrf,
        )
        self.assertEqual(a_login.status_code, 200)
        a_csrf = a_login.json()['csrfToken']
        self.assertEqual(a_login.json()['user']['role'], UserRole.ADMIN)
        self.assertTrue(a_login.json()['user']['permissions']['can_manage_team'])

        # 4. Super Admin cannot create manager using existing customer email
        collide = a_client.post(
            '/api/v1/manage/team/',
            data={
                'full_name': 'Collision',
                'email': '  CUST@example.com  ',
                'password': 'ManagerPassword!456',
                'password_confirm': 'ManagerPassword!456',
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=a_csrf,
        )
        self.assertEqual(collide.status_code, 400)
        self.assertIn('customer account', str(collide.json()))

        # 5. Super Admin creates Manager with limited access (no customers, no catalog initially)
        created = a_client.post(
            '/api/v1/manage/team/',
            data={
                'full_name': 'Kiran Mgr',
                'email': '  Kiran.Mgr@Example.com ',
                'default_phone': '9876543210',
                'password': 'ManagerPassword!456',
                'password_confirm': 'ManagerPassword!456',
                'can_adjust_order_price': False,
                'can_collect_cod': True,
                'can_restock_failed_delivery': False,
                'can_view_customers': False,
                'can_manage_catalog': False,
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=a_csrf,
        )
        self.assertEqual(created.status_code, 201)
        mgr_id = created.json()['user']['id']
        self.assertEqual(created.json()['user']['role'], UserRole.MANAGER)

        # 6. Manager logs in on SAME /api/v1/auth/login/ -> MANAGER role
        m_client, m_csrf = _csrf_client()
        m_login = m_client.post(
            '/api/v1/auth/login/',
            data={'email': 'kiran.mgr@example.com', 'password': 'ManagerPassword!456'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=m_csrf,
        )
        self.assertEqual(m_login.status_code, 200)
        m_csrf = m_login.json()['csrfToken']
        self.assertEqual(m_login.json()['user']['role'], UserRole.MANAGER)
        self.assertTrue(m_login.json()['user']['permissions']['can_access_console'])
        self.assertFalse(m_login.json()['user']['permissions']['can_manage_team'])

        # Manager sees overview & orders, blocked from customers/catalog/settings/team
        self.assertEqual(m_client.get('/api/v1/manage/overview/').status_code, 200)
        self.assertEqual(m_client.get('/api/v1/manage/orders/').status_code, 200)
        self.assertEqual(m_client.get('/api/v1/manage/customers/').status_code, 403)
        self.assertEqual(m_client.get('/api/v1/manage/catalog/').status_code, 403)
        self.assertEqual(m_client.get('/api/v1/manage/settings/').status_code, 403)
        self.assertEqual(m_client.get('/api/v1/manage/team/').status_code, 403)

        # Manager runs full order workflow: no_answer -> confirm -> pack -> dispatch -> deliver -> collect_cod
        act = lambda body: m_client.post(
            f'/api/v1/manage/orders/{self.order.reference}/action/',
            data=body,
            content_type='application/json',
            HTTP_X_CSRFTOKEN=m_csrf,
        )
        self.assertEqual(act({'action': 'no_answer', 'note': 'Busy'}).status_code, 200)
        # Manager cannot change price because can_adjust_order_price=False
        denied_price = act({'action': 'confirm', 'agreed_total_inr': '700', 'price_change_reason': 'Try', 'buyer_agreed': True})
        self.assertEqual(denied_price.status_code, 403)
        # Confirm at estimate succeeds
        self.assertEqual(act({'action': 'confirm'}).status_code, 200)
        self.assertEqual(act({'action': 'pack'}).status_code, 200)
        self.assertEqual(act({'action': 'dispatch'}).status_code, 200)
        self.assertEqual(act({'action': 'deliver'}).status_code, 200)
        self.assertEqual(act({'action': 'collect_cod', 'collected_amount_inr': '650'}).status_code, 200)

        # Super Admin grants can_view_customers & can_manage_catalog -> Manager immediately gains access!
        upd = a_client.patch(
            f'/api/v1/manage/team/{mgr_id}/',
            data={'can_view_customers': True, 'can_manage_catalog': True},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=a_csrf,
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(m_client.get('/api/v1/manage/customers/').status_code, 200)
        self.assertEqual(m_client.get('/api/v1/manage/catalog/').status_code, 200)

        # Super Admin disables manager -> cannot access console; cannot disable self (admin)
        self.assertEqual(
            a_client.patch(
                f'/api/v1/manage/team/{self.admin.pk}/',
                data={'is_active': False},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=a_csrf,
            ).status_code,
            400,
        )
        a_client.patch(
            f'/api/v1/manage/team/{mgr_id}/',
            data={'is_active': False},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=a_csrf,
        )
        self.assertEqual(m_client.get('/api/v1/manage/overview/').status_code, 403)
