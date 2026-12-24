from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog.models import FAQItem, MangoVariety, Pack, ServiceablePincode, StoreSettings


class Command(BaseCommand):
    help = (
        'Seed local demo data or publish sample varieties and packs for a paused storefront.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--public-preview',
            action='store_true',
            help='Publish sample varieties and packs without enabling orders or adding sample delivery areas.',
        )

    @transaction.atomic
    def handle(self, *args, **options):
        public_preview = options['public_preview']
        if public_preview:
            store, _ = StoreSettings.objects.select_for_update().get_or_create(pk=1)
            if store.ordering_open:
                raise CommandError('The public preview requires ordering to be paused.')
            if MangoVariety.objects.filter(is_archived=False, is_sample=False).exists():
                raise CommandError('The public catalog already has real varieties.')
        elif settings.IS_PRODUCTION:
            raise CommandError(
                'Local demo seeding is disabled in production. Use --public-preview for a paused storefront.'
            )
        else:
            self._seed_local_settings()

        created_v, created_p = self._seed_varieties(public_preview=public_preview)
        if public_preview:
            StoreSettings.objects.filter(pk=1, show_sample_notice=False).update(
                show_sample_notice=True,
                sample_notice_text='Sample catalog preview. Photos, prices, and stock counts are illustrative.',
            )
            self.stdout.write(self.style.SUCCESS(
                f'Public preview ready. Created {created_v} sample varieties and {created_p} sample packs.'
            ))
        else:
            self._seed_local_service_info(created_v, created_p)

    def _seed_local_settings(self):
        store, created = StoreSettings.objects.get_or_create(
            pk=1,
            defaults={
                'ordering_open': True,
                'hero_headline': 'Mangoes from our family farm',
                'farm_tagline': (
                    'Direct from our family mango farm in India. Pick your packs, review an estimated '
                    'Cash on Delivery total, and we will call to confirm your order and final amount.'
                ),
                'farm_story': (
                    'Sample story placeholder — replace this in Django Admin with your family farm’s '
                    'real story. Until now, our harvest has gone to factories; this store lets us '
                    'bring mangoes directly to households on a simple Cash on Delivery call-to-confirm flow.'
                ),
                'delivery_info': (
                    'Sample delivery policy — edit this in Django Admin with your real dispatch schedule, '
                    'covered PIN codes, and packing approach before opening orders publicly.'
                ),
                'cancellation_policy': (
                    'You can cancel your order from My Orders while it is awaiting our confirmation call. '
                    'After confirmation, please contact our team directly for any changes before dispatch.'
                ),
                'privacy_policy': (
                    'We collect your email for account sign-in and your name, phone number, and delivery '
                    'address only to confirm and deliver your mango order. We do not collect card, UPI, '
                    'or online payment details.'
                ),
                'show_sample_notice': True,
                'sample_notice_text': (
                    'Local demo catalog — sample varieties, illustrations, prices, stock, and PIN codes '
                    'for testing. Replace in Django Admin before launch.'
                ),
            },
        )
        if created:
            self.stdout.write(self.style.SUCCESS('Created StoreSettings (sample local mode, ordering OPEN).'))
        else:
            self.stdout.write('StoreSettings already exists — left untouched.')

    def _seed_varieties(self, *, public_preview):
        varieties = [
            {
                'slug': 'banganapalli',
                'name': 'Banganapalli',
                'tagline': 'Sample variety — mild, sweet golden flesh with smooth texture.',
                'description': (
                    'Sample listing for local testing. Replace with the actual mango varieties harvested '
                    'at your family farm, along with your own photos and notes.'
                ),
                'tasting_notes': 'Sample notes: sweet, low-fibre, mellow aroma.',
                'ripening_notes': 'Keep in a ventilated dry spot at room temperature until softly fragrant.',
                'season': 'Sample harvest label (update in Admin)',
                'sample_image_path': '/images/banganapalli.jpg',
                'image_alt': 'Sample illustration of Banganapalli golden mangoes in a paper-lined crate',
                'display_order': 1,
                'packs': [
                    {'sku': 'SAMPLE-BGP-2KG', 'label': '2 kg box', 'weight_grams': 2000, 'price_paise': 28000, 'available_stock': 15, 'max_per_order': 10, 'display_order': 1},
                    {'sku': 'SAMPLE-BGP-5KG', 'label': '5 kg box', 'weight_grams': 5000, 'price_paise': 60000, 'available_stock': 12, 'max_per_order': 8, 'display_order': 2},
                ],
            },
            {
                'slug': 'totapuri',
                'name': 'Totapuri',
                'tagline': 'Sample variety — tangy-sweet, firm flesh great for eating and kitchens.',
                'description': (
                    'Sample listing for local testing. Replace with your real farm varieties, harvest '
                    'details, pricing, and pack stock allocations.'
                ),
                'tasting_notes': 'Sample notes: crisp, tangy-sweet balance.',
                'ripening_notes': 'Store away from direct sunlight; use firmer fruit for slices or chutneys.',
                'season': 'Sample harvest label (update in Admin)',
                'sample_image_path': '/images/totapuri.jpg',
                'image_alt': 'Sample illustration of elongated Totapuri mangoes in a wooden harvest box',
                'display_order': 2,
                'packs': [
                    {'sku': 'SAMPLE-TTP-2KG', 'label': '2 kg box', 'weight_grams': 2000, 'price_paise': 22000, 'available_stock': 18, 'max_per_order': 10, 'display_order': 1},
                    {'sku': 'SAMPLE-TTP-5KG', 'label': '5 kg box', 'weight_grams': 5000, 'price_paise': 48000, 'available_stock': 10, 'max_per_order': 8, 'display_order': 2},
                ],
            },
            {
                'slug': 'neelam',
                'name': 'Neelam',
                'tagline': 'Sample variety — compact, fragrant mangoes known for a sweet finish.',
                'description': (
                    'Sample listing for local testing. Replace with your farm’s actual varieties and '
                    'allocate harvest boxes independently across pack SKUs.'
                ),
                'tasting_notes': 'Sample notes: fragrant, bright sweetness.',
                'ripening_notes': 'Unpack on arrival and let fruit breathe on dry paper or straw.',
                'season': 'Sample harvest label (update in Admin)',
                'sample_image_path': '/images/neelam.jpg',
                'image_alt': 'Sample illustration of plump Neelam mangoes in a cream-lined wooden box',
                'display_order': 3,
                'packs': [
                    {'sku': 'SAMPLE-NLM-2KG', 'label': '2 kg box', 'weight_grams': 2000, 'price_paise': 26000, 'available_stock': 14, 'max_per_order': 10, 'display_order': 1},
                    {'sku': 'SAMPLE-NLM-5KG', 'label': '5 kg box', 'weight_grams': 5000, 'price_paise': 56000, 'available_stock': 9, 'max_per_order': 8, 'display_order': 2},
                ],
            },
        ]

        created_v = 0
        created_p = 0
        for vdata in varieties:
            packs_data = vdata.pop('packs')
            if public_preview:
                vdata['description'] = 'A sample listing with illustrative photos, pack sizes, and prices.'
            variety, v_created = MangoVariety.objects.get_or_create(
                slug=vdata['slug'],
                defaults={**vdata, 'is_sample': True, 'is_available': True, 'is_archived': False},
            )
            if public_preview and (not variety.is_sample or variety.is_archived):
                continue
            if v_created:
                created_v += 1
            for pdata in packs_data:
                _, p_created = Pack.objects.get_or_create(
                    sku=pdata['sku'],
                    defaults={**pdata, 'variety': variety, 'is_sample': True, 'is_active': True, 'is_archived': False},
                )
                if p_created:
                    created_p += 1

        return created_v, created_p

    def _seed_local_service_info(self, created_v, created_p):
        pincodes = [
            {'pincode': '500001', 'area_name': 'Abids (Sample)', 'city': 'Hyderabad', 'state': 'Telangana', 'delivery_fee_paise': 5000, 'estimated_delivery': 'Sample estimate — confirm on call'},
            {'pincode': '520001', 'area_name': 'Governorpet (Sample)', 'city': 'Vijayawada', 'state': 'Andhra Pradesh', 'delivery_fee_paise': 4000, 'estimated_delivery': 'Sample estimate — confirm on call'},
            {'pincode': '560001', 'area_name': 'MG Road (Sample)', 'city': 'Bengaluru', 'state': 'Karnataka', 'delivery_fee_paise': 6000, 'estimated_delivery': 'Sample estimate — confirm on call'},
        ]
        created_pin = 0
        for pin_data in pincodes:
            _, pin_created = ServiceablePincode.objects.get_or_create(
                pincode=pin_data['pincode'],
                defaults={**pin_data, 'is_active': True, 'is_sample': True},
            )
            if pin_created:
                created_pin += 1

        faqs = [
            (
                1,
                'Do I have to pay online when placing an order?',
                'No. Get Mango accepts Cash on Delivery only. Nothing is paid online — our team calls to confirm your order and final amount before dispatch.',
            ),
            (
                2,
                'Why is the total shown as an estimate?',
                'Mango harvest availability and delivery details are confirmed on our phone call. You will always hear and agree to the final Cash on Delivery amount before we confirm and pack your order.',
            ),
            (
                3,
                'Can I cancel my order after submitting it?',
                'Yes. While your order is awaiting our confirmation call, you can cancel it directly from My Orders.',
            ),
            (
                4,
                'Which areas do you deliver to?',
                'Enter your 6-digit PIN code in the checkout form to see whether your area is currently serviceable and the applicable delivery fee.',
            ),
        ]
        created_faq = 0
        for order, q, a in faqs:
            _, faq_created = FAQItem.objects.get_or_create(
                question=q,
                defaults={'answer': a, 'display_order': order, 'is_active': True, 'is_sample': True},
            )
            if faq_created:
                created_faq += 1

        self.stdout.write(
            self.style.SUCCESS(
                f'Demo seed complete (non-destructive): '
                f'{created_v} varieties, {created_p} packs, {created_pin} sample PINs, {created_faq} FAQs created.'
            )
        )
