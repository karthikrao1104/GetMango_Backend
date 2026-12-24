from django.utils import timezone
from rest_framework import serializers

from core.money import format_inr, format_weight

from .models import Order, OrderEvent, OrderItem

FORBIDDEN_CLIENT_FIELDS = {
    'price',
    'unit_price',
    'unit_price_paise',
    'subtotal',
    'estimated_subtotal_paise',
    'delivery_fee',
    'delivery_fee_paise',
    'total',
    'total_paise',
    'estimated_total_paise',
    'agreed_total_paise',
    'payment_status',
    'payment_method',
    'cod_status',
    'status',
    'is_staff',
    'user',
    'user_id',
}


def format_ist(dt) -> str:
    if not dt:
        return ''
    return timezone.localtime(dt).strftime('%d %b %Y, %I:%M %p IST')


class OrderItemCustomerSerializer(serializers.ModelSerializer):
    weight_display = serializers.CharField(read_only=True)
    line_weight_display = serializers.CharField(read_only=True)
    unit_price_display = serializers.CharField(read_only=True)
    line_total_display = serializers.CharField(read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            'id',
            'variety_name',
            'variety_slug',
            'pack_label',
            'sku',
            'weight_grams',
            'weight_display',
            'quantity',
            'unit_price_paise',
            'unit_price_display',
            'line_total_paise',
            'line_total_display',
            'line_weight_display',
        ]


class OrderEventCustomerSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    timestamp_display = serializers.SerializerMethodField()

    class Meta:
        model = OrderEvent
        fields = ['id', 'status', 'status_label', 'actor_label', 'customer_message', 'created_at', 'timestamp_display']

    def get_timestamp_display(self, obj):
        return format_ist(obj.created_at)


class OrderSummaryCustomerSerializer(serializers.ModelSerializer):
    """Customer list view — excludes all private staff notes, call counts, and price-change reasons."""
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    cod_status_label = serializers.CharField(source='get_cod_status_display', read_only=True)
    estimated_total_display = serializers.CharField(read_only=True)
    agreed_total_display = serializers.CharField(read_only=True)
    effective_total_paise = serializers.IntegerField(read_only=True)
    effective_total_display = serializers.SerializerMethodField()
    total_weight_display = serializers.CharField(read_only=True)
    created_at_display = serializers.SerializerMethodField()
    can_customer_cancel = serializers.BooleanField(read_only=True)
    item_summary = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'reference',
            'status',
            'status_label',
            'payment_method',
            'cod_status',
            'cod_status_label',
            'total_boxes',
            'total_weight_grams',
            'total_weight_display',
            'estimated_subtotal_paise',
            'delivery_fee_paise',
            'estimated_total_paise',
            'estimated_total_display',
            'agreed_total_paise',
            'agreed_total_display',
            'effective_total_paise',
            'effective_total_display',
            'can_customer_cancel',
            'city',
            'pincode',
            'item_summary',
            'created_at',
            'created_at_display',
        ]

    def get_effective_total_display(self, obj):
        return format_inr(obj.effective_total_paise)

    def get_created_at_display(self, obj):
        return format_ist(obj.created_at)

    def get_item_summary(self, obj):
        parts = [f'{i.variety_name} ({i.pack_label}) × {i.quantity}' for i in obj.items.all()]
        return ', '.join(parts)


class OrderDetailCustomerSerializer(OrderSummaryCustomerSerializer):
    """Customer detail view — strictly excludes private staff notes and internal reasons."""
    items = OrderItemCustomerSerializer(many=True, read_only=True)
    events = OrderEventCustomerSerializer(many=True, read_only=True)
    estimated_subtotal_display = serializers.SerializerMethodField()
    delivery_fee_display = serializers.SerializerMethodField()
    full_address_line = serializers.CharField(read_only=True)

    class Meta(OrderSummaryCustomerSerializer.Meta):
        fields = OrderSummaryCustomerSerializer.Meta.fields + [
            'recipient_name',
            'phone',
            'customer_email',
            'address_line1',
            'locality',
            'landmark',
            'state',
            'delivery_note',
            'full_address_line',
            'estimated_subtotal_display',
            'delivery_fee_display',
            'items',
            'events',
        ]

    def get_estimated_subtotal_display(self, obj):
        return format_inr(obj.estimated_subtotal_paise)

    def get_delivery_fee_display(self, obj):
        return format_inr(obj.delivery_fee_paise)


class QuoteLineInputSerializer(serializers.Serializer):
    pack_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100)


class QuoteRequestSerializer(serializers.Serializer):
    pincode = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    items = QuoteLineInputSerializer(many=True, allow_empty=False)


class CheckoutPlaceSerializer(serializers.Serializer):
    idempotency_key = serializers.CharField(max_length=128)
    quote_token = serializers.CharField(required=False, allow_blank=True, default='')
    items = QuoteLineInputSerializer(many=True, allow_empty=False)
    delivery = serializers.DictField(required=False, default=dict)
    clear_from_cart = serializers.BooleanField(required=False, default=True)
