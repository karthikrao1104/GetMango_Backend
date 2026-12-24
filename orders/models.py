import secrets
import string

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from catalog.models import Pack
from core.money import format_inr, format_weight

REFERENCE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def generate_order_reference() -> str:
    today = timezone.localdate().strftime('%Y%m%d')
    suffix = ''.join(secrets.choice(REFERENCE_ALPHABET) for _ in range(6))
    return f'GM-{today}-{suffix}'


class OrderStatus(models.TextChoices):
    AWAITING_CALL = 'AWAITING_CALL', 'Awaiting call'
    CONFIRMED = 'CONFIRMED', 'Confirmed'
    PACKED = 'PACKED', 'Packed'
    OUT_FOR_DELIVERY = 'OUT_FOR_DELIVERY', 'Out for delivery'
    DELIVERED = 'DELIVERED', 'Delivered'
    DELIVERY_FAILED = 'DELIVERY_FAILED', 'Delivery failed'
    CANCELLED = 'CANCELLED', 'Cancelled'


class PaymentMethod(models.TextChoices):
    COD = 'COD', 'Cash on Delivery'


class CODStatus(models.TextChoices):
    UNCOLLECTED = 'UNCOLLECTED', 'Pending COD'
    COLLECTED = 'COLLECTED', 'Collected'
    CANCELLED = 'CANCELLED', 'Cancelled'


class CancelledByRole(models.TextChoices):
    CUSTOMER = 'CUSTOMER', 'Customer'
    STAFF = 'STAFF', 'Staff'


class Order(models.Model):
    reference = models.CharField(max_length=32, unique=True, default=generate_order_reference, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='orders',
    )
    idempotency_key = models.CharField(max_length=128, db_index=True)
    request_fingerprint = models.CharField(max_length=64, editable=False)

    # Buyer & delivery snapshot (survives address and profile edits; optional for sample testing)
    recipient_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    customer_email = models.EmailField(max_length=254, blank=True)
    address_line1 = models.CharField('house / flat / street', max_length=255, blank=True)
    locality = models.CharField('village / locality', max_length=150, blank=True)
    landmark = models.CharField(max_length=150, blank=True)
    city = models.CharField('city / district', max_length=120, blank=True)
    state = models.CharField(max_length=120, blank=True)
    pincode = models.CharField('PIN code', max_length=6, db_index=True, blank=True)
    delivery_note = models.CharField(max_length=300, blank=True)

    # Totals in integer paise (exact end-to-end)
    total_boxes = models.PositiveIntegerField()
    total_weight_grams = models.PositiveIntegerField()
    estimated_subtotal_paise = models.PositiveIntegerField()
    delivery_fee_paise = models.PositiveIntegerField()
    estimated_total_paise = models.PositiveIntegerField()
    agreed_total_paise = models.PositiveIntegerField(null=True, blank=True)
    confirmed_buyer_agreed = models.BooleanField(default=False)
    # Staff-only reason when agreed_total differs from estimated_total (never serialized to buyers)
    price_change_reason = models.TextField(blank=True)

    # Payment & COD collection
    payment_method = models.CharField(
        max_length=16,
        choices=PaymentMethod.choices,
        default=PaymentMethod.COD,
        editable=False,
    )
    cod_status = models.CharField(
        max_length=16,
        choices=CODStatus.choices,
        default=CODStatus.UNCOLLECTED,
        db_index=True,
    )
    cod_collected_amount_paise = models.PositiveIntegerField(null=True, blank=True)
    cod_collected_at = models.DateTimeField(null=True, blank=True)
    cod_collected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cod_collections',
    )
    # Staff-only private COD note
    cod_collection_note = models.TextField(blank=True)

    # Fulfilment lifecycle
    status = models.CharField(
        max_length=24,
        choices=OrderStatus.choices,
        default=OrderStatus.AWAITING_CALL,
        db_index=True,
    )
    cancelled_by_role = models.CharField(
        max_length=16,
        choices=CancelledByRole.choices,
        blank=True,
    )
    cancellation_reason = models.TextField(blank=True)

    # Stock restoration guard (restored at most once)
    stock_restored = models.BooleanField(default=False)
    stock_restored_at = models.DateTimeField(null=True, blank=True)
    stock_restored_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='restocked_orders',
    )

    # Staff-only call queue metadata (never exposed to customers)
    call_attempts = models.PositiveIntegerField(default=0)
    last_call_at = models.DateTimeField(null=True, blank=True)
    next_callback_at = models.DateTimeField(null=True, blank=True, db_index=True)

    # Lifecycle timestamps
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    packed_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'order'
        verbose_name_plural = 'orders'
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'idempotency_key'],
                name='orders_unique_user_idempotency_key',
            ),
            models.CheckConstraint(condition=Q(total_boxes__gte=1), name='order_boxes_positive'),
            models.CheckConstraint(condition=Q(estimated_total_paise__gte=0), name='order_est_total_non_neg'),
            models.CheckConstraint(
                condition=Q(agreed_total_paise__isnull=True) | Q(agreed_total_paise__gte=0),
                name='order_agreed_total_non_neg',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['cod_status', 'status']),
            models.Index(fields=['phone']),
        ]
        permissions = [
            ('can_view_call_queue', 'Can view owner call queue'),
            ('can_manage_orders', 'Can call, confirm, pack, dispatch, and cancel orders'),
            ('can_adjust_order_price', 'Can change agreed COD amount on confirmation'),
            ('can_collect_cod', 'Can record Cash on Delivery collection'),
            ('can_restock_failed_delivery', 'Can restock perishable items after failed delivery review'),
        ]

    def __str__(self):
        return f'{self.reference} — {self.recipient_name} ({self.get_status_display()})'

    @property
    def effective_total_paise(self) -> int:
        return self.agreed_total_paise if self.agreed_total_paise is not None else self.estimated_total_paise

    @property
    def estimated_total_display(self) -> str:
        return format_inr(self.estimated_total_paise)

    @property
    def agreed_total_display(self) -> str:
        return format_inr(self.agreed_total_paise) if self.agreed_total_paise is not None else ''

    @property
    def total_weight_display(self) -> str:
        return format_weight(self.total_weight_grams)

    @property
    def can_customer_cancel(self) -> bool:
        return self.status == OrderStatus.AWAITING_CALL

    @property
    def full_address_line(self) -> str:
        parts = [self.address_line1, self.locality]
        if self.landmark:
            parts.append(f'Near {self.landmark}')
        city_state = ', '.join(p for p in (self.city, self.state) if p)
        if city_state and self.pincode:
            parts.append(f'{city_state} - {self.pincode}')
        elif city_state:
            parts.append(city_state)
        elif self.pincode:
            parts.append(self.pincode)
        return ', '.join(p for p in parts if p)


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    pack = models.ForeignKey(Pack, on_delete=models.PROTECT, related_name='order_items')
    # Immutable snapshots of product & pricing at order time
    variety_name = models.CharField(max_length=120)
    variety_slug = models.SlugField(max_length=100)
    pack_label = models.CharField(max_length=80)
    sku = models.CharField(max_length=64)
    weight_grams = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField()
    unit_price_paise = models.PositiveIntegerField()
    line_total_paise = models.PositiveIntegerField()

    class Meta:
        ordering = ['id']
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gte=1), name='order_item_qty_positive'),
            models.CheckConstraint(condition=Q(unit_price_paise__gte=0), name='order_item_unit_non_neg'),
            models.CheckConstraint(condition=Q(line_total_paise__gte=0), name='order_item_line_non_neg'),
        ]

    def __str__(self):
        return f'{self.variety_name} ({self.pack_label}) x {self.quantity}'

    @property
    def weight_display(self) -> str:
        return format_weight(self.weight_grams)

    @property
    def line_weight_display(self) -> str:
        return format_weight(self.weight_grams * self.quantity)

    @property
    def unit_price_display(self) -> str:
        return format_inr(self.unit_price_paise)

    @property
    def line_total_display(self) -> str:
        return format_inr(self.line_total_paise)


class OrderEvent(models.Model):
    """Customer-visible timeline events. Never store private remarks or call notes here."""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='events')
    created_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='order_events',
    )
    actor_label = models.CharField(max_length=60, default='System')
    status = models.CharField(max_length=24, choices=OrderStatus.choices)
    customer_message = models.CharField(max_length=320)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.order.reference} · {self.get_status_display()}: {self.customer_message[:50]}'


class StaffNoteKind(models.TextChoices):
    NOTE = 'NOTE', 'Internal note'
    CALL_NO_ANSWER = 'CALL_NO_ANSWER', 'Call — no answer'
    CALLBACK = 'CALLBACK', 'Callback scheduled'
    PRICE_ADJUSTMENT = 'PRICE_ADJUSTMENT', 'Agreed amount adjusted'
    STATUS_CHANGE = 'STATUS_CHANGE', 'Status change'
    CANCELLATION = 'CANCELLATION', 'Cancellation'
    DELIVERY_FAILED = 'DELIVERY_FAILED', 'Delivery failed'
    RESTOCK = 'RESTOCK', 'Stock restored'
    COD_COLLECTION = 'COD_COLLECTION', 'COD collection recorded'


class OrderStaffNote(models.Model):
    """Strictly staff-only internal log. Never exposed in any customer API."""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='staff_notes')
    created_at = models.DateTimeField(auto_now_add=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='order_staff_notes',
    )
    kind = models.CharField(max_length=24, choices=StaffNoteKind.choices, default=StaffNoteKind.NOTE)
    body = models.TextField()
    callback_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'staff note'
        verbose_name_plural = 'staff notes'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.order.reference} [{self.get_kind_display()}]'
