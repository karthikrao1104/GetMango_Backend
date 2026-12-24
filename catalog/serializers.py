from rest_framework import serializers

from core.money import format_inr, format_weight

from .models import FAQItem, MangoVariety, Pack, ServiceablePincode, StoreSettings, VarietyImage


class FAQItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = FAQItem
        fields = ['id', 'question', 'answer', 'is_sample']


class StoreSettingsPublicSerializer(serializers.ModelSerializer):
    faqs = serializers.SerializerMethodField()
    has_contact_details = serializers.SerializerMethodField()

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
            'has_contact_details',
            'faqs',
        ]

    def get_faqs(self, obj):
        items = FAQItem.objects.filter(is_active=True)
        return FAQItemSerializer(items, many=True).data

    def get_has_contact_details(self, obj):
        return bool(obj.support_phone or obj.support_email or obj.instagram_url)


class VarietyImageSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    class Meta:
        model = VarietyImage
        fields = ['id', 'url', 'alt_text', 'display_order']

    def get_url(self, obj):
        try:
            return obj.image.url
        except ValueError:
            return ''


class PackSerializer(serializers.ModelSerializer):
    weight_display = serializers.CharField(read_only=True)
    price_display = serializers.CharField(read_only=True)
    price_per_kg_paise = serializers.IntegerField(read_only=True)
    price_per_kg_display = serializers.SerializerMethodField()
    is_orderable = serializers.BooleanField(read_only=True)
    variety_name = serializers.CharField(source='variety.name', read_only=True)
    variety_slug = serializers.CharField(source='variety.slug', read_only=True)
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = Pack
        fields = [
            'id',
            'sku',
            'variety_name',
            'variety_slug',
            'image_url',
            'label',
            'weight_grams',
            'weight_display',
            'price_paise',
            'price_display',
            'price_per_kg_paise',
            'price_per_kg_display',
            'available_stock',
            'max_per_order',
            'fruit_count_note',
            'is_active',
            'is_archived',
            'is_orderable',
            'is_sample',
        ]

    def get_price_per_kg_display(self, obj):
        return f'{format_inr(obj.price_per_kg_paise)}/kg'

    def get_image_url(self, obj):
        return obj.variety.primary_image_url


class MangoVarietyListSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()
    image_alt_text = serializers.SerializerMethodField()
    packs = serializers.SerializerMethodField()
    min_price_paise = serializers.SerializerMethodField()
    min_price_per_kg_paise = serializers.SerializerMethodField()
    in_stock = serializers.SerializerMethodField()
    total_available_packs = serializers.SerializerMethodField()

    class Meta:
        model = MangoVariety
        fields = [
            'id',
            'slug',
            'name',
            'tagline',
            'season',
            'image_url',
            'image_alt_text',
            'is_available',
            'is_sample',
            'in_stock',
            'total_available_packs',
            'min_price_paise',
            'min_price_per_kg_paise',
            'packs',
        ]

    def _active_packs(self, obj):
        return [p for p in obj.packs.all() if p.is_active and not p.is_archived]

    def get_image_url(self, obj):
        return obj.primary_image_url

    def get_image_alt_text(self, obj):
        return obj.image_alt or f'{obj.name} mango pack'

    def get_packs(self, obj):
        return PackSerializer(self._active_packs(obj), many=True).data

    def get_min_price_paise(self, obj):
        packs = self._active_packs(obj)
        return min((p.price_paise for p in packs), default=None)

    def get_min_price_per_kg_paise(self, obj):
        packs = self._active_packs(obj)
        return min((p.price_per_kg_paise for p in packs), default=None)

    def get_in_stock(self, obj):
        return obj.is_available and any(p.available_stock > 0 for p in self._active_packs(obj))

    def get_total_available_packs(self, obj):
        if not obj.is_available:
            return 0
        return sum(p.available_stock for p in self._active_packs(obj))


class MangoVarietyDetailSerializer(MangoVarietyListSerializer):
    gallery = serializers.SerializerMethodField()

    class Meta(MangoVarietyListSerializer.Meta):
        fields = MangoVarietyListSerializer.Meta.fields + [
            'description',
            'tasting_notes',
            'ripening_notes',
            'gallery',
        ]

    def get_gallery(self, obj):
        items = []
        primary_url = obj.primary_image_url
        if primary_url:
            items.append({
                'id': 'primary',
                'url': primary_url,
                'alt_text': obj.image_alt or f'{obj.name} mangoes packed for delivery',
                'display_order': -1,
            })
        for g in obj.gallery_images.all():
            items.append(VarietyImageSerializer(g).data)
        return items


class ServiceablePincodeSerializer(serializers.ModelSerializer):
    delivery_fee_display = serializers.SerializerMethodField()

    class Meta:
        model = ServiceablePincode
        fields = [
            'pincode',
            'area_name',
            'city',
            'state',
            'delivery_fee_paise',
            'delivery_fee_display',
            'estimated_delivery',
            'is_active',
            'is_sample',
        ]

    def get_delivery_fee_display(self, obj):
        return format_inr(obj.delivery_fee_paise)
