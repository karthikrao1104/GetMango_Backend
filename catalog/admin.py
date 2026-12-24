from django import forms
from django.contrib import admin, messages
from django.db.models import ProtectedError

from core.money import format_inr, paise_to_rupees_str, rupees_to_paise

from .models import FAQItem, MangoVariety, Pack, ServiceablePincode, StoreSettings, VarietyImage


class StoreSettingsAdminForm(forms.ModelForm):
    class Meta:
        model = StoreSettings
        fields = '__all__'


@admin.register(StoreSettings)
class StoreSettingsAdmin(admin.ModelAdmin):
    form = StoreSettingsAdminForm
    fieldsets = (
        (
            'Ordering Control',
            {
                'fields': ('ordering_open', 'harvest_status_note'),
                'description': (
                    'Orders remain open unless switched OFF here or from the Owner/Manager Desk. '
                    'The harvest status note is shown only when ordering is paused.'
                ),
            },
        ),
        (
            'Homepage & Story',
            {
                'fields': ('hero_headline', 'farm_tagline', 'farm_story'),
            },
        ),
        (
            'Contact & Links (leave blank to hide)',
            {
                'fields': (
                    'public_site_url',
                    'instagram_display_name',
                    'instagram_url',
                    'support_phone',
                    'support_email',
                    'business_details',
                ),
            },
        ),
        (
            'Delivery & Policies',
            {
                'fields': ('default_delivery_estimate', 'delivery_info', 'cancellation_policy', 'privacy_policy'),
            },
        ),
        (
            'Development Sample Banner',
            {
                'fields': ('show_sample_notice', 'sample_notice_text'),
            },
        ),
    )
    readonly_fields = ('instagram_display_name',)

    def has_add_permission(self, request):
        return not StoreSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


class ServiceablePincodeAdminForm(forms.ModelForm):
    delivery_fee_inr = forms.DecimalField(
        label='Delivery fee (₹)',
        min_value=0,
        decimal_places=2,
        max_digits=9,
        help_text='Enter rupees (e.g., 50 or 50.00). Stored safely as integer paise.',
    )

    class Meta:
        model = ServiceablePincode
        exclude = ('delivery_fee_paise',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields['delivery_fee_inr'].initial = paise_to_rupees_str(self.instance.delivery_fee_paise)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.delivery_fee_paise = rupees_to_paise(self.cleaned_data['delivery_fee_inr'])
        if commit:
            instance.save()
        return instance


@admin.register(ServiceablePincode)
class ServiceablePincodeAdmin(admin.ModelAdmin):
    form = ServiceablePincodeAdminForm
    list_display = ('pincode', 'city', 'state', 'area_name', 'delivery_fee_display', 'is_active', 'is_sample')
    list_filter = ('is_active', 'state', 'is_sample')
    search_fields = ('pincode', 'city', 'area_name', 'state')

    @admin.display(description='Delivery fee', ordering='delivery_fee_paise')
    def delivery_fee_display(self, obj):
        return format_inr(obj.delivery_fee_paise)


class PackAdminForm(forms.ModelForm):
    price_inr = forms.DecimalField(
        label='Price per pack (₹)',
        min_value=1,
        decimal_places=2,
        max_digits=9,
        help_text='Enter rupees (e.g., 600 or 600.00). Stored as integer paise.',
    )

    class Meta:
        model = Pack
        exclude = ('price_paise',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields['price_inr'].initial = paise_to_rupees_str(self.instance.price_paise)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.price_paise = rupees_to_paise(self.cleaned_data['price_inr'])
        if commit:
            instance.save()
        return instance


class PackInline(admin.TabularInline):
    model = Pack
    form = PackAdminForm
    extra = 0
    fields = (
        'sku',
        'label',
        'weight_grams',
        'price_inr',
        'available_stock',
        'max_per_order',
        'is_active',
        'is_archived',
    )


class VarietyImageInline(admin.TabularInline):
    model = VarietyImage
    extra = 0
    fields = ('image', 'alt_text', 'display_order')


@admin.register(MangoVariety)
class MangoVarietyAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'season', 'is_available', 'is_archived', 'is_sample', 'display_order')
    list_filter = ('is_available', 'is_archived', 'is_sample')
    search_fields = ('name', 'slug', 'description')
    prepopulated_fields = {'slug': ('name',)}
    inlines = (PackInline, VarietyImageInline)
    actions = ('archive_varieties',)

    @admin.action(description='Archive selected varieties (preserves order history)')
    def archive_varieties(self, request, queryset):
        updated = queryset.update(is_archived=True, is_available=False)
        self.message_user(request, f'Archived {updated} variety record(s).', messages.SUCCESS)

    def delete_model(self, request, obj):
        try:
            super().delete_model(request, obj)
        except ProtectedError:
            self.message_user(
                request,
                'This variety has packs linked to historical orders. Archive it instead of deleting.',
                messages.ERROR,
            )


@admin.register(Pack)
class PackAdmin(admin.ModelAdmin):
    form = PackAdminForm
    list_display = (
        'sku',
        'variety',
        'label',
        'weight_display',
        'price_display',
        'available_stock',
        'is_active',
        'is_archived',
        'is_sample',
    )
    list_filter = ('is_active', 'is_archived', 'is_sample', 'variety')
    search_fields = ('sku', 'label', 'variety__name')
    actions = ('archive_packs',)

    @admin.action(description='Archive selected packs (preserves order history)')
    def archive_packs(self, request, queryset):
        updated = queryset.update(is_archived=True, is_active=False)
        self.message_user(request, f'Archived {updated} pack(s).', messages.SUCCESS)

    def delete_model(self, request, obj):
        try:
            super().delete_model(request, obj)
        except ProtectedError:
            self.message_user(
                request,
                'This pack is referenced by past orders and cannot be deleted. Archive it instead.',
                messages.ERROR,
            )


@admin.register(FAQItem)
class FAQItemAdmin(admin.ModelAdmin):
    list_display = ('question', 'display_order', 'is_active', 'is_sample')
    list_filter = ('is_active', 'is_sample')
    search_fields = ('question', 'answer')
