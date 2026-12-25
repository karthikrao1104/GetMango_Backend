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

    def test_admin_updates_store_and_adds_a_pack_and_delivery_pin_for_checkout(self):
        client, csrf_token = _csrf_client()
        client.force_login(self.admin)
        headers = {'content_type': 'application/json', 'HTTP_X_CSRFTOKEN': csrf_token}

        pack_payload = {
            'variety': self.variety.pk,
            'sku': 'MGMT-NEW-2KG',
            'label': '2 kg box',
            'weight_grams': '2000',
            'price_inr': '275.50',
            'available_stock': '4',
        }
        pack_url = '/api/v1/manage/catalog/packs/'
        reply = client.post(pack_url, {**pack_payload, 'max_per_order': 0}, **headers)
        self.assertEqual(reply.status_code, 400)
        reply = client.post(pack_url, pack_payload, **headers)
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.json()['price_paise'], 27550)
        pack_id = reply.json()['id']
        self.assertEqual(client.post(pack_url, pack_payload, **headers).status_code, 400)

        reply = client.post('/api/v1/manage/catalog/pincodes/', {
            'pincode': '517131',
            'city': 'Chittoor',
            'state': 'Andhra Pradesh',
            'delivery_fee_inr': '50',
        }, **headers)
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.json()['delivery_fee_paise'], 5000)

        settings_payload = {
            'ordering_open': True,
            'show_sample_notice': False,
            'public_site_url': 'https://getmangoo.vercel.app',
            'support_phone': '+919876543210',
            'support_email': 'support@example.com',
            'instagram_url': 'https://www.instagram.com/example/',
        }
        settings_url = '/api/v1/manage/settings/'
        self.assertEqual(client.patch(settings_url, {'ordering_open': False}, **headers).status_code, 200)
        quote_payload = {'items': [{'pack_id': pack_id, 'quantity': 1}], 'pincode': '517131'}
        quote_url = '/api/v1/checkout/quote/'
        reply = client.post(quote_url, quote_payload, **headers)
        self.assertEqual(reply.status_code, 409)
        self.assertEqual(reply.json()['code'], 'ordering_closed')

        reply = client.patch(settings_url, settings_payload, **headers)
        self.assertEqual(reply.status_code, 200)
        public = client.get('/api/v1/catalog/settings/')
        self.assertIn('no-store', public.headers['Cache-Control'])
        for key, value in settings_payload.items():
            self.assertEqual(public.json()[key], value)

        reply = client.post(quote_url, quote_payload, **headers)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()['estimated_total_paise'], 32550)
        reply = client.post(quote_url, {**quote_payload, 'pincode': '999999'}, **headers)
        self.assertEqual(reply.status_code, 400)
        self.assertEqual(reply.json()['code'], 'unserviceable_pincode')

    def test_store_defaults_open_and_manager_or_admin_can_toggle_order_sessions(self):
        # Fresh StoreSettings rows default to ordering_open=True
        StoreSettings.objects.all().delete()
        fresh = StoreSettings.get_solo()
        self.assertTrue(fresh.ordering_open)

        # Create a manager with no catalog/settings permissions
        manager = User.objects.create_user(
            email='toggle.mgr@example.com',
            password='ManagerPassword!456',
            full_name='Toggle Manager',
            role=UserRole.MANAGER,
            is_staff=True,
        )
        self.assertTrue(manager.get_effective_permissions()['can_toggle_ordering'])
        self.assertFalse(manager.get_effective_permissions()['can_manage_store_settings'])
        self.assertFalse(self.customer.get_effective_permissions()['can_toggle_ordering'])

        toggle_url = '/api/v1/manage/ordering-status/'
        quote_url = '/api/v1/checkout/quote/'
        quote_payload = {'items': [{'pack_id': self.pack.id, 'quantity': 1}], 'pincode': '500001'}

        # Anonymous and customer cannot view or toggle ordering status
        anon = Client()
        self.assertEqual(anon.get(toggle_url).status_code, 403)
        c_client, c_csrf = _csrf_client()
        c_client.force_login(self.customer)
        self.assertEqual(c_client.get(toggle_url).status_code, 403)
        self.assertEqual(
            c_client.patch(
                toggle_url,
                {'ordering_open': False},
                content_type='application/json',
                HTTP_X_CSRFTOKEN=c_csrf,
            ).status_code,
            403,
        )

        # Manager pauses ordering via dedicated switch endpoint (while /settings/ stays 403)
        m_client, m_csrf = _csrf_client()
        m_client.force_login(manager)
        self.assertEqual(m_client.get('/api/v1/manage/settings/').status_code, 403)
        paused = m_client.patch(
            toggle_url,
            {'ordering_open': False, 'harvest_status_note': 'Picking next batch.'},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=m_csrf,
        )
        self.assertEqual(paused.status_code, 200)
        self.assertFalse(paused.json()['ordering_open'])
        self.assertEqual(paused.json()['harvest_status_note'], 'Picking next batch.')

        # While paused, checkout quote is blocked with clear paused message
        blocked = c_client.post(
            quote_url,
            quote_payload,
            content_type='application/json',
            HTTP_X_CSRFTOKEN=c_csrf,
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()['code'], 'ordering_closed')
        self.assertIn('Orders are currently paused.', blocked.json()['detail'])
        self.assertIn('Picking next batch.', blocked.json()['detail'])

        # Manager switches ordering back ON -> customer can quote and place order into DB
        reopened = m_client.patch(
            toggle_url,
            {'ordering_open': True},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=m_csrf,
        )
        self.assertEqual(reopened.status_code, 200)
        self.assertTrue(reopened.json()['ordering_open'])

        quote_res = c_client.post(
            quote_url,
            quote_payload,
            content_type='application/json',
            HTTP_X_CSRFTOKEN=c_csrf,
        )
        self.assertEqual(quote_res.status_code, 200)
        order_res = c_client.post(
            '/api/v1/checkout/orders/',
            {
                'idempotency_key': 'after-reopen-1',
                'quote_token': quote_res.json()['quote_token'],
                'items': quote_payload['items'],
                'delivery': {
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
            },
            content_type='application/json',
            HTTP_X_CSRFTOKEN=c_csrf,
        )
        self.assertEqual(order_res.status_code, 201)

        # Django Admin desk toggle works for both Manager and Admin (CSRF enforced)
        desk_res = m_client.post('/admin/toggle-ordering/', {'ordering_open': 'false'}, HTTP_X_CSRFTOKEN=m_csrf)
        self.assertEqual(desk_res.status_code, 302)
        fresh.refresh_from_db()
        self.assertFalse(fresh.ordering_open)

        a_client, a_csrf = _csrf_client()
        a_client.force_login(self.admin)
        dash = a_client.get('/admin/')
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'Open orders')
        a_client.post('/admin/toggle-ordering/', {'ordering_open': 'true'}, HTTP_X_CSRFTOKEN=a_csrf)
        fresh.refresh_from_db()
        self.assertTrue(fresh.ordering_open)

    def test_create_variety_with_initial_packs_atomically(self):
        import json

        client, csrf = _csrf_client()
        client.force_login(self.admin)

        # Duplicate SKU rolls back the entire variety creation
        bad_res = client.post(
            '/api/v1/manage/catalog/varieties/',
            data={
                'name': 'Alphonso Rollback',
                'packs': json.dumps([
                    {
                        'sku': 'ALP-2KG',
                        'label': '2 kg box',
                        'weight_grams': 2000,
                        'price_inr': '450',
                        'available_stock': 10,
                    },
                    {
                        'sku': 'ALP-2KG',
                        'label': '5 kg box',
                        'weight_grams': 5000,
                        'price_inr': '950',
                        'available_stock': 5,
                    },
                ]),
            },
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(bad_res.status_code, 400)
        self.assertFalse(MangoVariety.objects.filter(name='Alphonso Rollback').exists())

        # Valid variety + 2 packs creates everything atomically and serves it publicly
        ok_res = client.post(
            '/api/v1/manage/catalog/varieties/',
            data={
                'name': 'Alphonso',
                'season': 'April – June',
                'tagline': 'Rich golden flesh',
                'description': 'Classic farm-grown Alphonso mangoes.',
                'tasting_notes': 'Sweet, aromatic, smooth',
                'ripening_notes': 'Keep in a dry ventilated place.',
                'is_available': 'true',
                'packs': json.dumps([
                    {
                        'sku': 'ALP-2KG',
                        'label': '2 kg box',
                        'weight_grams': 2000,
                        'price_inr': '450',
                        'available_stock': 12,
                        'max_per_order': 8,
                    },
                    {
                        'sku': 'ALP-5KG',
                        'label': '5 kg box',
                        'weight_grams': 5000,
                        'price_inr': '1050.50',
                        'available_stock': 6,
                    },
                ]),
            },
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(ok_res.status_code, 201)
        data = ok_res.json()
        self.assertEqual(len(data['packs']), 2)
        self.assertEqual(data['packs'][0]['sku'], 'ALP-2KG')
        self.assertEqual(data['packs'][1]['price_paise'], 105050)
        self.assertEqual(data['tasting_notes'], 'Sweet, aromatic, smooth')

        public = client.get('/api/v1/catalog/varieties/alphonso/')
        self.assertEqual(public.status_code, 200)
        self.assertTrue(public.json()['in_stock'])
        self.assertEqual(public.json()['total_available_packs'], 18)

    def test_hide_restore_and_safe_delete_for_varieties_and_packs(self):
        manager = User.objects.create_user(
            email='cat.mgr@example.com',
            password='ManagerPassword!456',
            full_name='Catalog Manager',
            role=UserRole.MANAGER,
            is_staff=True,
            can_manage_catalog=True,
        )
        client, csrf = _csrf_client()
        client.force_login(manager)
        headers = {'content_type': 'application/json', 'HTTP_X_CSRFTOKEN': csrf}

        # 1. Existing variety/pack linked to an order cannot be deleted (409 -> use Hide)
        del_linked_v = client.delete(f'/api/v1/manage/catalog/varieties/{self.variety.pk}/', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(del_linked_v.status_code, 409)
        self.assertEqual(del_linked_v.json()['code'], 'linked_to_orders')
        del_linked_p = client.delete(f'/api/v1/manage/catalog/packs/{self.pack.pk}/', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(del_linked_p.status_code, 409)

        # 2. Hiding variety removes it from customer storefront; restoring brings it back
        hide_v = client.patch(f'/api/v1/manage/catalog/varieties/{self.variety.pk}/', {'is_archived': True}, **headers)
        self.assertEqual(hide_v.status_code, 200)
        self.assertEqual(client.get(f'/api/v1/catalog/varieties/{self.variety.slug}/').status_code, 404)
        self.assertEqual(client.get('/api/v1/catalog/varieties/').json()['count'], 0)

        show_v = client.patch(f'/api/v1/manage/catalog/varieties/{self.variety.pk}/', {'is_archived': False}, **headers)
        self.assertEqual(show_v.status_code, 200)
        self.assertEqual(client.get(f'/api/v1/catalog/varieties/{self.variety.slug}/').status_code, 200)

        # 3. Unreferenced pack & variety can be permanently deleted (204)
        temp_v = MangoVariety.objects.create(slug='temp-mango', name='Temp Mango', description='Delete me')
        temp_p = Pack.objects.create(
            sku='TMP-1KG',
            variety=temp_v,
            label='1 kg box',
            weight_grams=1000,
            price_paise=15000,
            available_stock=2,
        )
        self.assertEqual(client.delete(f'/api/v1/manage/catalog/packs/{temp_p.pk}/', HTTP_X_CSRFTOKEN=csrf).status_code, 204)
        self.assertFalse(Pack.objects.filter(pk=temp_p.pk).exists())
        self.assertEqual(client.delete(f'/api/v1/manage/catalog/varieties/{temp_v.pk}/', HTTP_X_CSRFTOKEN=csrf).status_code, 204)
        self.assertFalse(MangoVariety.objects.filter(pk=temp_v.pk).exists())
