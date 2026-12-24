from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers

from accounts.models import User, UserRole
from catalog.models import MangoVariety, Pack, ServiceablePincode, StoreSettings
from core.money import format_inr, rupees_to_paise
from core.validators import normalize_email_address, normalize_indian_mobile, normalize_pincode
from orders.models import Order, OrderEvent, OrderItem, OrderStaffNote


def _fmt_ist(dt) -> str:
    if not dt:
        return ''
    return timezone.localtime(dt).strftime('%d %b %Y, %I:%M %p IST')


class StaffOrderItemSerializer(serializers.ModelSerializer):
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


class StaffOrderEventSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    timestamp_display = serializers.SerializerMethodField()

    class Meta:
        model = OrderEvent
        fields = ['id', 'status', 'status_label', 'actor_label', 'customer_message', 'created_at', 'timestamp_display']

    def get_timestamp_display(self, obj):
        return _fmt_ist(obj.created_at)


class StaffNoteSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)
    author_email = serializers.CharField(source='author.email', default='System', read_only=True)
    timestamp_display = serializers.SerializerMethodField()
    callback_display = serializers.SerializerMethodField()

    class Meta:
        model = OrderStaffNote
        fields = ['id', 'kind', 'kind_label', 'author_email', 'body', 'callback_at', 'callback_display', 'created_at', 'timestamp_display']

    def get_timestamp_display(self, obj):
        return _fmt_ist(obj.created_at)

    def get_callback_display(self, obj):
        return _fmt_ist(obj.callback_at)


class StaffOrderSummarySerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    cod_status_label = serializers.CharField(source='get_cod_status_display', read_only=True)
    estimated_total_display = serializers.CharField(read_only=True)
    agreed_total_display = serializers.CharField(read_only=True)
    effective_total_paise = serializers.IntegerField(read_only=True)
    effective_total_display = serializers.SerializerMethodField()
    total_weight_display = serializers.CharField(read_only=True)
    created_at_display = serializers.SerializerMethodField()
    next_callback_display = serializers.SerializerMethodField()
    item_summary = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id',
            'reference',
            'recipient_name',
            'phone',
            'customer_email',
            'city',
            'state',
            'pincode',
            'status',
            'status_label',
            'cod_status',
            'cod_status_label',
            'total_boxes',
            'total_weight_grams',
            'total_weight_display',
            'estimated_total_paise',
            'estimated_total_display',
            'agreed_total_paise',
            'agreed_total_display',
            'effective_total_paise',
            'effective_total_display',
            'call_attempts',
            'next_callback_at',
            'next_callback_display',
            'stock_restored',
            'item_summary',
            'created_at',
            'created_at_display',
        ]

    def get_effective_total_display(self, obj):
        return format_inr(obj.effective_total_paise)

    def get_created_at_display(self, obj):
        return _fmt_ist(obj.created_at)

    def get_next_callback_display(self, obj):
        return _fmt_ist(obj.next_callback_at)

    def get_item_summary(self, obj):
        return ', '.join(f'{i.variety_name} ({i.pack_label}) × {i.quantity}' for i in obj.items.all())


class StaffOrderDetailSerializer(StaffOrderSummarySerializer):
    items = StaffOrderItemSerializer(many=True, read_only=True)
    events = StaffOrderEventSerializer(many=True, read_only=True)
    staff_notes = StaffNoteSerializer(many=True, read_only=True)
    estimated_subtotal_display = serializers.SerializerMethodField()
    delivery_fee_display = serializers.SerializerMethodField()
    cod_collected_display = serializers.SerializerMethodField()
    cod_collected_at_display = serializers.SerializerMethodField()
    full_address_line = serializers.CharField(read_only=True)

    class Meta(StaffOrderSummarySerializer.Meta):
        fields = StaffOrderSummarySerializer.Meta.fields + [
            'address_line1',
            'locality',
            'landmark',
            'delivery_note',
            'full_address_line',
            'estimated_subtotal_paise',
            'estimated_subtotal_display',
            'delivery_fee_paise',
            'delivery_fee_display',
            'confirmed_buyer_agreed',
            'price_change_reason',
            'cod_collected_amount_paise',
            'cod_collected_display',
            'cod_collected_at',
            'cod_collected_at_display',
            'cod_collection_note',
            'cancelled_by_role',
            'cancellation_reason',
            'items',
            'events',
            'staff_notes',
        ]

    def get_estimated_subtotal_display(self, obj):
        return format_inr(obj.estimated_subtotal_paise)

    def get_delivery_fee_display(self, obj):
        return format_inr(obj.delivery_fee_paise)

    def get_cod_collected_display(self, obj):
        return format_inr(obj.cod_collected_amount_paise) if obj.cod_collected_amount_paise is not None else ''

    def get_cod_collected_at_display(self, obj):
        return _fmt_ist(obj.cod_collected_at)


class TeamUserSerializer(serializers.ModelSerializer):
    role_label = serializers.CharField(source='get_role_display', read_only=True)
    order_count = serializers.IntegerField(read_only=True, default=0)
    joined_display = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id',
            'email',
            'full_name',
            'default_phone',
            'role',
            'role_label',
            'is_active',
            'is_staff',
            'is_superuser',
            'can_adjust_order_price',
            'can_collect_cod',
            'can_restock_failed_delivery',
            'can_view_customers',
            'can_manage_catalog',
            'order_count',
            'date_joined',
            'joined_display',
        ]

    def get_joined_display(self, obj):
        return _fmt_ist(obj.date_joined)


class CreateManagerSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    default_phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)
    can_adjust_order_price = serializers.BooleanField(default=True)
    can_collect_cod = serializers.BooleanField(default=True)
    can_restock_failed_delivery = serializers.BooleanField(default=False)
    can_view_customers = serializers.BooleanField(default=True)
    can_manage_catalog = serializers.BooleanField(default=True)

    def validate_full_name(self, value):
        cleaned = (value or '').strip()
        if len(cleaned) < 2:
            raise serializers.ValidationError('Enter the manager’s full name.')
        return cleaned

    def validate_email(self, value):
        normalized = normalize_email_address(value)
        if not normalized:
            raise serializers.ValidationError('Enter a valid email address.')
        existing = User.objects.filter(email=normalized).first()
        if existing is not None:
            if not existing.is_staff and not existing.is_superuser:
                raise serializers.ValidationError(
                    'This email already belongs to a customer account. Use a separate email so customer and manager accounts never collide.'
                )
            raise serializers.ValidationError(
                'An admin or manager account already exists with this email address.'
            )
        return normalized

    def validate_default_phone(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            return ''
        try:
            return normalize_indian_mobile(cleaned)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0])

    def validate(self, attrs):
        if attrs['password'] != attrs['password_confirm']:
            raise serializers.ValidationError({'password_confirm': 'Passwords do not match.'})
        temp_user = User(email=attrs['email'], full_name=attrs['full_name'])
        try:
            password_validation.validate_password(attrs['password'], user=temp_user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'password': list(exc.messages)})
        return attrs


class UpdateTeamUserSerializer(serializers.Serializer):
    is_active = serializers.BooleanField(required=False)
    full_name = serializers.CharField(max_length=150, required=False)
    default_phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    can_adjust_order_price = serializers.BooleanField(required=False)
    can_collect_cod = serializers.BooleanField(required=False)
    can_restock_failed_delivery = serializers.BooleanField(required=False)
    can_view_customers = serializers.BooleanField(required=False)
    can_manage_catalog = serializers.BooleanField(required=False)

    def validate_default_phone(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            return ''
        try:
            return normalize_indian_mobile(cleaned)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0])


class ManagePackSerializer(serializers.ModelSerializer):
    price_inr = serializers.SerializerMethodField()
    price_display = serializers.CharField(read_only=True)
    weight_display = serializers.CharField(read_only=True)
    variety_name = serializers.CharField(source='variety.name', read_only=True)

    class Meta:
        model = Pack
        fields = [
            'id',
            'sku',
            'variety',
            'variety_name',
            'label',
            'weight_grams',
            'weight_display',
            'price_paise',
            'price_inr',
            'price_display',
            'available_stock',
            'max_per_order',
            'fruit_count_note',
            'is_active',
            'is_archived',
            'is_sample',
            'display_order',
        ]

    def get_price_inr(self, obj):
        return f'{obj.price_paise / 100:.2f}'.rstrip('0').rstrip('.')


class ManageVarietySerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()
    packs = ManagePackSerializer(many=True, read_only=True)

    class Meta:
        model = MangoVariety
        fields = [
            'id',
            'slug',
            'name',
            'tagline',
            'description',
            'tasting_notes',
            'ripening_notes',
            'season',
            'image_url',
            'image_alt',
            'is_available',
            'is_archived',
            'is_sample',
            'display_order',
            'packs',
        ]

    def get_image_url(self, obj):
        return obj.primary_image_url


class ManagePincodeSerializer(serializers.ModelSerializer):
    delivery_fee_inr = serializers.DecimalField(
        max_digits=9, decimal_places=2, min_value=0, write_only=True, required=False
    )
    delivery_fee_display = serializers.SerializerMethodField()
    delivery_fee_value = serializers.SerializerMethodField()

    class Meta:
        model = ServiceablePincode
        fields = [
            'id',
            'pincode',
            'area_name',
            'city',
            'state',
            'delivery_fee_paise',
            'delivery_fee_inr',
            'delivery_fee_value',
            'delivery_fee_display',
            'estimated_delivery',
            'is_active',
            'is_sample',
        ]
        extra_kwargs = {'delivery_fee_paise': {'required': False}}

    def get_delivery_fee_display(self, obj):
        return format_inr(obj.delivery_fee_paise)

    def get_delivery_fee_value(self, obj):
        return f'{obj.delivery_fee_paise / 100:.2f}'.rstrip('0').rstrip('.')

    def validate_pincode(self, value):
        try:
            return normalize_pincode(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0])

    def validate(self, attrs):
        if 'delivery_fee_inr' in attrs:
            attrs['delivery_fee_paise'] = rupees_to_paise(attrs.pop('delivery_fee_inr'))
        elif not self.instance and 'delivery_fee_paise' not in attrs:
            raise serializers.ValidationError({'delivery_fee_inr': 'Enter a delivery fee in rupees.'})
        return attrs


class OrderingStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = StoreSettings
        fields = ['ordering_open', 'harvest_status_note']


class ManageStoreSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = StoreSettings
        fields = [
            'store_name',
            'ordering_open',
            'harvest_status_note',
            'hero_headline',
            'farm_tagline',
            'farm_story',
            'public_site_url',
            'instagram_display_name',
            'instagram_url',
            'support_phone',
            'support_email',
            'business_details',
            'default_delivery_estimate',
            'delivery_info',
            'cancellation_policy',
            'privacy_policy',
            'show_sample_notice',
            'sample_notice_text',
        ]
        read_only_fields = ['store_name', 'instagram_display_name']
