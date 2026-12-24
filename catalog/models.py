from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from core.money import format_inr, format_weight
from core.validators import normalize_pincode, validate_image_upload, validate_pincode


class StoreSettings(models.Model):
    store_name = models.CharField(max_length=80, default='Get Mango', editable=False)
    ordering_open = models.BooleanField(
        default=True,
        help_text='Keep ON to accept customer orders. Switch OFF anytime from the Manager or Admin panel to pause ordering.',
    )
    harvest_status_note = models.CharField(
        max_length=240,
        blank=True,
        help_text='Shown on the storefront only when ordering is paused.',
    )
    hero_headline = models.CharField(max_length=120, default='Mangoes from our family farm')
    farm_tagline = models.CharField(
        max_length=280,
        default=(
            'Direct from our family mango farm in India. Choose your packs, review an estimated '
            'Cash on Delivery total, and we will call to confirm your order and final amount.'
        ),
    )
    farm_story = models.TextField(
        blank=True,
        help_text='Enter your family farm story here. Avoid unverified claims or fabricated dates.',
    )
    public_site_url = models.URLField(blank=True, help_text='Optional public origin once your domain is chosen.')
    instagram_display_name = models.CharField(max_length=80, default='Get Mango')
    instagram_url = models.URLField(
        blank=True,
        help_text='Leave blank until you decide on your Instagram handle. Unconfigured links stay hidden.',
    )
    support_phone = models.CharField(
        max_length=30,
        blank=True,
        help_text='Leave blank to hide until confirmed. Displayed as a tap-to-call link when set.',
    )
    support_email = models.EmailField(
        blank=True,
        help_text='Leave blank to hide until confirmed.',
    )
    business_details = models.TextField(
        blank=True,
        help_text='Optional public business details. Do not enter a private address you do not want published.',
    )
    default_delivery_estimate = models.CharField(
        max_length=120,
        blank=True,
        help_text='Optional estimate shown where a PIN code has no custom estimate.',
    )
    delivery_info = models.TextField(
        blank=True,
        help_text='Editable delivery explanation displayed on the Delivery & Help page.',
    )
    cancellation_policy = models.TextField(
        blank=True,
        help_text='Editable cancellation policy shown to customers.',
    )
    privacy_policy = models.TextField(
        blank=True,
        help_text='Editable privacy note explaining how customer data is used.',
    )
    show_sample_notice = models.BooleanField(
        default=False,
        help_text='Show a clear banner that catalog entries are sample development data.',
    )
    sample_notice_text = models.CharField(
        max_length=240,
        default='Sample catalog for testing — replace with real varieties, photos, prices, and PIN codes before launch.',
        blank=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'store settings'
        verbose_name_plural = 'store settings'

    def __str__(self):
        state = 'Ordering OPEN' if self.ordering_open else 'Ordering PAUSED'
        return f'Get Mango Settings ({state})'

    def save(self, *args, **kwargs):
        self.pk = 1
        self.store_name = 'Get Mango'
        self.instagram_display_name = 'Get Mango'
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Store settings cannot be deleted.')

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class FAQItem(models.Model):
    question = models.CharField(max_length=220)
    answer = models.TextField()
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    is_sample = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'FAQ item'
        verbose_name_plural = 'FAQ items'
        ordering = ['display_order', 'id']

    def __str__(self):
        return self.question


class ServiceablePincode(models.Model):
    pincode = models.CharField(max_length=6, unique=True, validators=[validate_pincode])
    area_name = models.CharField(max_length=120, blank=True)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=120)
    delivery_fee_paise = models.PositiveIntegerField(
        help_text='Delivery charge in integer paise (e.g., 5000 for ₹50). Unknown PINs are rejected.'
    )
    estimated_delivery = models.CharField(
        max_length=120,
        blank=True,
        help_text='Optional delivery timing note shown to buyers in this PIN code.',
    )
    is_active = models.BooleanField(default=True)
    is_sample = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'serviceable PIN code'
        verbose_name_plural = 'serviceable PIN codes'
        ordering = ['pincode']
        constraints = [
            models.CheckConstraint(condition=Q(delivery_fee_paise__gte=0), name='pincode_fee_non_negative'),
        ]

    def __str__(self):
        status = 'Active' if self.is_active else 'Paused'
        return f'{self.pincode} — {self.city} ({format_inr(self.delivery_fee_paise)}, {status})'

    def clean(self):
        super().clean()
        self.pincode = normalize_pincode(self.pincode)

    def save(self, *args, **kwargs):
        self.pincode = normalize_pincode(self.pincode)
        super().save(*args, **kwargs)


class MangoVariety(models.Model):
    slug = models.SlugField(max_length=100, unique=True)
    name = models.CharField(max_length=120)
    tagline = models.CharField(max_length=200, blank=True)
    description = models.TextField()
    tasting_notes = models.TextField(blank=True)
    ripening_notes = models.TextField(blank=True)
    season = models.CharField(max_length=120, blank=True)
    image = models.ImageField(
        upload_to='varieties/',
        blank=True,
        null=True,
        validators=[validate_image_upload],
        help_text='Upload an actual farm photo (JPG, PNG, or WebP, max 5 MB).',
    )
    image_alt = models.CharField(max_length=200, blank=True)
    sample_image_path = models.CharField(
        max_length=255,
        blank=True,
        help_text='Used only when no uploaded image exists (for local sample illustrations).',
    )
    is_available = models.BooleanField(default=True)
    is_archived = models.BooleanField(
        default=False,
        help_text='Archive varieties instead of deleting so historical orders remain intact.',
    )
    is_sample = models.BooleanField(default=False)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'mango variety'
        verbose_name_plural = 'mango varieties'
        ordering = ['display_order', 'name']
        indexes = [
            models.Index(fields=['is_archived', 'is_available', 'display_order']),
        ]

    def __str__(self):
        suffix = ' [Archived]' if self.is_archived else (' [Sample]' if self.is_sample else '')
        return f'{self.name}{suffix}'

    @property
    def primary_image_url(self) -> str:
        if self.image:
            try:
                return self.image.url
            except ValueError:
                pass
        return self.sample_image_path or ''


class VarietyImage(models.Model):
    variety = models.ForeignKey(MangoVariety, on_delete=models.CASCADE, related_name='gallery_images')
    image = models.ImageField(upload_to='varieties/gallery/', validators=[validate_image_upload])
    alt_text = models.CharField(max_length=200)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'variety gallery image'
        verbose_name_plural = 'variety gallery images'
        ordering = ['display_order', 'id']

    def __str__(self):
        return f'{self.variety.name} — {self.alt_text[:40]}'


class Pack(models.Model):
    sku = models.CharField(
        max_length=64,
        unique=True,
        help_text='Unique SKU for this pack size. Stock is tracked independently per SKU.',
    )
    variety = models.ForeignKey(MangoVariety, on_delete=models.PROTECT, related_name='packs')
    label = models.CharField(max_length=80, help_text='e.g., 2 kg box or 5 kg box')
    weight_grams = models.PositiveIntegerField(help_text='Total net pack weight in grams (e.g., 5000 for 5 kg).')
    price_paise = models.PositiveIntegerField(
        help_text='Current estimated price per pack in integer paise (e.g., 60000 for ₹600).'
    )
    available_stock = models.PositiveIntegerField(
        default=0,
        help_text=(
            'Independent box count for this SKU. Allocate your harvest across pack sizes carefully '
            'so the same mangoes are not counted twice.'
        ),
    )
    max_per_order = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Optional maximum number of this pack allowed per single order.',
    )
    fruit_count_note = models.CharField(
        max_length=120,
        blank=True,
        help_text='Leave blank unless you know the reliable count for this pack.',
    )
    is_active = models.BooleanField(default=True)
    is_archived = models.BooleanField(
        default=False,
        help_text='Archive discontinued packs instead of deleting so saved orders remain intact.',
    )
    is_sample = models.BooleanField(default=False)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'pack'
        verbose_name_plural = 'packs'
        ordering = ['variety__display_order', 'display_order', 'weight_grams']
        constraints = [
            models.CheckConstraint(condition=Q(weight_grams__gt=0), name='pack_weight_positive'),
            models.CheckConstraint(condition=Q(price_paise__gt=0), name='pack_price_positive'),
            models.CheckConstraint(condition=Q(available_stock__gte=0), name='pack_stock_non_negative'),
            models.CheckConstraint(
                condition=Q(max_per_order__isnull=True) | Q(max_per_order__gt=0),
                name='pack_max_per_order_positive',
            ),
        ]
        indexes = [
            models.Index(fields=['variety', 'is_active', 'is_archived']),
        ]

    def __str__(self):
        return f'{self.variety.name} — {self.label} ({self.sku}) · {format_inr(self.price_paise)}'

    def save(self, *args, **kwargs):
        self.sku = (self.sku or '').strip().upper()
        super().save(*args, **kwargs)

    @property
    def weight_display(self) -> str:
        return format_weight(self.weight_grams)

    @property
    def price_display(self) -> str:
        return format_inr(self.price_paise)

    @property
    def price_per_kg_paise(self) -> int:
        if self.weight_grams <= 0:
            return 0
        return round((self.price_paise * 1000) / self.weight_grams)

    @property
    def is_orderable(self) -> bool:
        return (
            self.is_active
            and not self.is_archived
            and self.available_stock > 0
            and self.variety.is_available
            and not self.variety.is_archived
        )
