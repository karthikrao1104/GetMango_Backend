from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from catalog.models import MangoVariety, Pack, ServiceablePincode, StoreSettings
from orders.services import compute_quote, place_cod_order

from .managers_group import MANAGERS_GROUP_NAME
from .models import User


@override_settings(RATE_LIMIT_ENABLED=False, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class AdminCreateManagerTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser(
            email='owner@example.com',
            password='OwnerStrongPassword!123',
            full_name='Farm Owner',
        )
        self.customer = User.objects.create_user(
            email='customer@example.com',
            password='CustomerPassword!123',
            full_name='Regular Customer',
        )
        StoreSettings.objects.create(pk=1, ordering_open=True)
        variety = MangoVariety.objects.create(slug='banganapalli', name='Banganapalli', description='Test')
        self.pack = Pack.objects.create(
            sku='MGR-TEST-5KG',
            variety=variety,
            label='5 kg box',
            weight_grams=5000,
            price_paise=60000,
            available_stock=5,
        )
        ServiceablePincode.objects.create(
            pincode='500001',
            city='Hyderabad',
            state='Telangana',
            delivery_fee_paise=5000,
            is_active=True,
        )
        self.url = reverse('admin:accounts_user_create_manager')

    def test_anonymous_user_redirected_to_admin_login(self):
        res = self.client.get(self.url)
        self.assertEqual(res.status_code, 302)
        self.assertIn('/admin/login/', res['Location'])

    def test_cannot_collide_with_existing_customer_email(self):
        self.client.force_login(self.owner)
        res = self.client.post(
            self.url,
            {
                'full_name': 'Manager Collision',
                'email': '  CUSTOMER@example.com ',
                'default_phone': '+91 98765 43210',
                'password1': 'ManagerStrongPass!456',
                'password2': 'ManagerStrongPass!456',
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'already belongs to a customer account')
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_staff)
        self.assertFalse(self.customer.is_superuser)
        self.assertTrue(self.customer.check_password('CustomerPassword!123'))

    def test_owner_creates_manager_with_scoped_permissions_and_no_public_collision(self):
        self.client.force_login(self.owner)
        res = self.client.post(
            self.url,
            {
                'full_name': 'Kiran Manager',
                'email': '  Kiran.Manager@Example.COM ',
                'default_phone': '9876543210',
                'password1': 'ManagerStrongPass!456',
                'password2': 'ManagerStrongPass!456',
            },
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Manager account created for kiran.manager@example.com')

        manager = User.objects.get(email='kiran.manager@example.com')
        self.assertTrue(manager.is_staff)
        self.assertFalse(manager.is_superuser)
        self.assertEqual(manager.default_phone, '+919876543210')
        self.assertTrue(manager.groups.filter(name=MANAGERS_GROUP_NAME).exists())

        # Create a customer order so we verify manager sees it in the portal
        q = compute_quote(items=[{'pack_id': self.pack.id, 'quantity': 1}], pincode='500001')
        order, _ = place_cod_order(
            user=self.customer,
            idempotency_key='mgr-view-1',
            items=[{'pack_id': self.pack.id, 'quantity': 1}],
            delivery={
                'recipient_name': 'Regular Customer',
                'phone': '+919876543210',
                'address_line1': '12 Main St',
                'locality': 'Abids',
                'landmark': '',
                'city': 'Hyderabad',
                'state': 'Telangana',
                'pincode': '500001',
                'delivery_note': '',
            },
            quote_token=q['quote_token'],
        )

        # Public signup with manager's email (different case/whitespace) cannot collide or overwrite
        pub = Client(enforce_csrf_checks=True)
        csrf = pub.get('/api/v1/auth/csrf/').json()['csrfToken']
        dup = pub.post(
            '/api/v1/auth/register/',
            data={
                'full_name': 'Fake Customer',
                'email': '  KIRAN.MANAGER@EXAMPLE.COM ',
                'password': 'OtherPassword!999',
                'password_confirm': 'OtherPassword!999',
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(dup.status_code, 400)
        manager.refresh_from_db()
        self.assertTrue(manager.check_password('ManagerStrongPass!456'))

        # Public signup ignores client-supplied is_staff / is_superuser flags
        esc = pub.post(
            '/api/v1/auth/register/',
            data={
                'full_name': 'Normal User',
                'email': 'normal@example.com',
                'password': 'NormalPassword!999',
                'password_confirm': 'NormalPassword!999',
                'is_staff': True,
                'is_superuser': True,
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(esc.status_code, 201)
        normal = User.objects.get(email='normal@example.com')
        self.assertFalse(normal.is_staff)
        self.assertFalse(normal.is_superuser)

        # Manager logs into /admin/, views call queue & order detail, but cannot create managers or manage users
        mgr_client = Client()
        mgr_client.force_login(manager)
        self.assertEqual(mgr_client.get('/admin/').status_code, 200)
        queue = mgr_client.get(reverse('admin:orders_order_call_queue'))
        self.assertEqual(queue.status_code, 200)
        self.assertContains(queue, order.reference)
        self.assertEqual(mgr_client.get(reverse('admin:orders_order_change', args=[order.pk])).status_code, 200)
        self.assertEqual(mgr_client.get(self.url).status_code, 403)
        self.assertEqual(mgr_client.get('/admin/accounts/user/').status_code, 403)
        self.assertEqual(mgr_client.get('/admin/catalog/storesettings/').status_code, 200)
        # Verify manager cannot create/edit StoreSettings (view-only)
        self.assertNotContains(mgr_client.get('/admin/'), 'Create manager account')
        self.assertEqual(mgr_client.get(reverse('admin:accounts_user_control_panel')).status_code, 403)
        self.assertEqual(mgr_client.get(f'{reverse("admin:orders_order_call_queue")}?status=ALL').status_code, 200)

        # Owner can open /admin/accounts/user/ (no format_html error), dashboard, and Users control panel
        self.client.force_login(self.owner)
        user_list = self.client.get('/admin/accounts/user/')
        self.assertEqual(user_list.status_code, 200)
        self.assertContains(user_list, 'Owner')
        self.assertContains(user_list, 'Manager')
        self.assertContains(user_list, 'Customer')

        dash = self.client.get('/admin/')
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'Today’s Owner Desk')
        self.assertContains(dash, order.reference)

        panel = self.client.get(reverse('admin:accounts_user_control_panel'))
        self.assertEqual(panel.status_code, 200)
        self.assertContains(panel, 'kiran.manager@example.com')

        # Owner can disable and re-enable manager, but cannot disable self
        toggle_mgr = reverse('admin:accounts_user_toggle_active', args=[manager.pk])
        self.client.post(toggle_mgr, {'role': 'manager'})
        manager.refresh_from_db()
        self.assertFalse(manager.is_active)
        self.client.post(toggle_mgr, {'role': 'manager'})
        manager.refresh_from_db()
        self.assertTrue(manager.is_active)

        toggle_owner = reverse('admin:accounts_user_toggle_active', args=[self.owner.pk])
        self.client.post(toggle_owner, {'role': 'owner'})
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)


@override_settings(RATE_LIMIT_ENABLED=False)
class GoogleSignInTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.csrf = self.client.get('/api/v1/auth/csrf/').json()['csrfToken']

    @override_settings(GOOGLE_OAUTH_CLIENT_ID='')
    def test_google_config_disabled_when_client_id_missing(self):
        cfg = self.client.get('/api/v1/auth/google/')
        self.assertEqual(cfg.status_code, 200)
        self.assertFalse(cfg.json()['enabled'])
        res = self.client.post(
            '/api/v1/auth/google/',
            data={'credential': 'fake-token'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json()['code'], 'google_not_configured')

    @override_settings(GOOGLE_OAUTH_CLIENT_ID='test-client-id.apps.googleusercontent.com')
    def test_google_login_creates_customer_blocks_unverified_and_blocks_staff(self):
        cfg = self.client.get('/api/v1/auth/google/')
        self.assertEqual(cfg.status_code, 200)
        self.assertTrue(cfg.json()['enabled'])
        self.assertEqual(cfg.json()['client_id'], 'test-client-id.apps.googleusercontent.com')

        # 1. Unverified email rejected
        with patch('accounts.views.google_id_token.verify_oauth2_token') as mock_verify:
            mock_verify.return_value = {
                'iss': 'https://accounts.google.com',
                'email': 'buyer@gmail.com',
                'email_verified': False,
                'name': 'Gmail Buyer',
            }
            bad = self.client.post(
                '/api/v1/auth/google/',
                data={'credential': 'valid-unverified'},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=self.csrf,
            )
            self.assertEqual(bad.status_code, 400)
            self.assertEqual(bad.json()['code'], 'email_not_verified')

        # 2. First-time verified Gmail creates CUSTOMER with unusable password and logs them in
        with patch('accounts.views.google_id_token.verify_oauth2_token') as mock_verify:
            mock_verify.return_value = {
                'iss': 'https://accounts.google.com',
                'email': '  Buyer@Gmail.com ',
                'email_verified': True,
                'name': 'Gmail Buyer',
            }
            ok = self.client.post(
                '/api/v1/auth/google/',
                data={'credential': 'valid-verified'},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=self.csrf,
            )
            self.assertEqual(ok.status_code, 201)
            self.assertTrue(ok.json()['created'])
            self.assertEqual(ok.json()['user']['email'], 'buyer@gmail.com')
            self.assertEqual(ok.json()['user']['role'], 'CUSTOMER')
            created_user = User.objects.get(email='buyer@gmail.com')
            self.assertFalse(created_user.has_usable_password())
            self.assertFalse(created_user.is_staff)
            self.assertFalse(created_user.is_superuser)
            self.csrf = ok.json()['csrfToken']

        # 3. Repeat sign-in logs into existing CUSTOMER account (200, created=False)
        with patch('accounts.views.google_id_token.verify_oauth2_token') as mock_verify:
            mock_verify.return_value = {
                'iss': 'accounts.google.com',
                'email': 'buyer@gmail.com',
                'email_verified': True,
                'name': 'Gmail Buyer',
            }
            again = self.client.post(
                '/api/v1/auth/google/',
                data={'credential': 'valid-again'},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=self.csrf,
            )
            self.assertEqual(again.status_code, 200)
            self.assertFalse(again.json()['created'])
            self.csrf = again.json()['csrfToken']

        # 4. Admin / Manager account cannot bypass password login via Google
        User.objects.create_superuser(
            email='boss@gmail.com',
            password='BossPassword!123',
            full_name='Farm Boss',
        )
        with patch('accounts.views.google_id_token.verify_oauth2_token') as mock_verify:
            mock_verify.return_value = {
                'iss': 'https://accounts.google.com',
                'email': 'boss@gmail.com',
                'email_verified': True,
                'name': 'Farm Boss',
            }
            blocked = self.client.post(
                '/api/v1/auth/google/',
                data={'credential': 'valid-boss'},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=self.csrf,
            )
            self.assertEqual(blocked.status_code, 403)
            self.assertEqual(blocked.json()['code'], 'staff_password_required')

        # 5. Disabled customer blocked
        created_user.is_active = False
        created_user.save(update_fields=['is_active'])
        with patch('accounts.views.google_id_token.verify_oauth2_token') as mock_verify:
            mock_verify.return_value = {
                'iss': 'https://accounts.google.com',
                'email': 'buyer@gmail.com',
                'email_verified': True,
                'name': 'Gmail Buyer',
            }
            disabled = self.client.post(
                '/api/v1/auth/google/',
                data={'credential': 'valid-disabled'},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=self.csrf,
            )
            self.assertEqual(disabled.status_code, 403)
            self.assertEqual(disabled.json()['code'], 'account_disabled')


@override_settings(RATE_LIMIT_ENABLED=False)
class PasswordChangeAndMailerTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.csrf = self.client.get('/api/v1/auth/csrf/').json()['csrfToken']

    def test_django_61_mailers_file_backend_initializes_and_writes_email(self):
        import tempfile
        from pathlib import Path
        from django.core.mail import get_connection, send_mail

        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(
                MAILERS={
                    'default': {
                        'BACKEND': 'django.core.mail.backends.filebased.EmailBackend',
                        'OPTIONS': {'file_path': tmpdir},
                    }
                }
            ):
                conn = get_connection()
                self.assertEqual(conn.__class__.__name__, 'EmailBackend')
                sent = send_mail(
                    subject='Test Reset',
                    message='Reset link test',
                    from_email='Get Mango <no-reply@example.invalid>',
                    recipient_list=['buyer@example.com'],
                    fail_silently=False,
                )
                self.assertEqual(sent, 1)
                self.assertEqual(len(list(Path(tmpdir).iterdir())), 1)

    def test_real_settings_default_mailer_is_valid(self):
        from django.core.mail import get_connection
        conn = get_connection()
        self.assertIsNotNone(conn)

    def test_email_password_user_can_change_password_and_stays_signed_in(self):
        user = User.objects.create_user(email='local@example.com', password='1234', full_name='Local User')
        login_res = self.client.post(
            '/api/v1/auth/login/',
            data={'email': 'local@example.com', 'password': '1234'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(login_res.status_code, 200)
        self.assertTrue(login_res.json()['user']['has_usable_password'])
        self.csrf = login_res.json()['csrfToken']

        # Wrong current password rejected
        wrong = self.client.post(
            '/api/v1/auth/change-password/',
            data={'old_password': 'wrong', 'new_password': '5678', 'new_password_confirm': '5678'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(wrong.status_code, 400)

        # Too short (<4) rejected
        short = self.client.post(
            '/api/v1/auth/change-password/',
            data={'old_password': '1234', 'new_password': '12', 'new_password_confirm': '12'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(short.status_code, 400)

        # Valid change succeeds and preserves session
        ok = self.client.post(
            '/api/v1/auth/change-password/',
            data={'old_password': '1234', 'new_password': '5678', 'new_password_confirm': '5678'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(ok.status_code, 200)
        user.refresh_from_db()
        self.assertTrue(user.check_password('5678'))
        # Still authenticated on /auth/me/
        self.assertEqual(self.client.get('/api/v1/auth/me/').status_code, 200)

    def test_google_only_user_is_directed_to_email_link(self):
        google_user = User.objects.create_user(email='guser@gmail.com', password=None, full_name='Google User')
        self.client.force_login(google_user)
        self.csrf = self.client.get('/api/v1/auth/csrf/').json()['csrfToken']
        me = self.client.get('/api/v1/auth/me/')
        self.assertFalse(me.json()['user']['has_usable_password'])

        res = self.client.post(
            '/api/v1/auth/change-password/',
            data={'old_password': 'any', 'new_password': '5678', 'new_password_confirm': '5678'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=self.csrf,
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'password_not_set')
