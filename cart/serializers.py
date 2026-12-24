from rest_framework import serializers

from catalog.models import Pack
from core.money import format_inr, format_weight

from .models import Cart


def serialize_cart_state(cart: Cart) -> dict:
    items_qs = cart.items.select_related('pack', 'pack__variety').order_by('created_at', 'id')
    items = []
    subtotal_paise = 0
    total_boxes = 0
    total_weight_grams = 0
    has_issues = False

    for ci in items_qs:
        pack = ci.pack
        variety = pack.variety
        line_total_paise = pack.price_paise * ci.quantity
        line_weight_grams = pack.weight_grams * ci.quantity

        issue = None
        if not pack.is_active or pack.is_archived or not variety.is_available or variety.is_archived:
            issue = 'unavailable'
            has_issues = True
        elif pack.available_stock == 0:
            issue = 'out_of_stock'
            has_issues = True
        elif ci.quantity > pack.available_stock:
            issue = 'insufficient_stock'
            has_issues = True
        elif pack.max_per_order and ci.quantity > pack.max_per_order:
            issue = 'exceeds_limit'
            has_issues = True

        if issue is None:
            subtotal_paise += line_total_paise
            total_boxes += ci.quantity
            total_weight_grams += line_weight_grams
        else:
            # Still include line total in informational display when pack exists
            subtotal_paise += line_total_paise
            total_boxes += ci.quantity
            total_weight_grams += line_weight_grams

        items.append({
            'id': ci.id,
            'pack_id': pack.id,
            'sku': pack.sku,
            'variety_name': variety.name,
            'variety_slug': variety.slug,
            'image_url': variety.primary_image_url,
            'label': pack.label,
            'weight_grams': pack.weight_grams,
            'weight_display': format_weight(pack.weight_grams),
            'unit_price_paise': pack.price_paise,
            'unit_price_display': format_inr(pack.price_paise),
            'quantity': ci.quantity,
            'line_total_paise': line_total_paise,
            'line_total_display': format_inr(line_total_paise),
            'line_weight_grams': line_weight_grams,
            'line_weight_display': format_weight(line_weight_grams),
            'available_stock': pack.available_stock,
            'max_per_order': pack.max_per_order,
            'is_orderable': pack.is_orderable,
            'issue': issue,
        })

    return {
        'items': items,
        'total_boxes': total_boxes,
        'total_weight_grams': total_weight_grams,
        'total_weight_display': format_weight(total_weight_grams) if total_weight_grams else '0 kg',
        'subtotal_paise': subtotal_paise,
        'subtotal_display': format_inr(subtotal_paise),
        'has_issues': has_issues,
    }


class CartItemAddSerializer(serializers.Serializer):
    pack_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100)


class CartItemUpdateSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1, max_value=100)


class CartMergeEntrySerializer(serializers.Serializer):
    pack_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100)


class CartMergeSerializer(serializers.Serializer):
    merge_id = serializers.CharField(max_length=128)
    items = CartMergeEntrySerializer(many=True, allow_empty=True)

    def validate_merge_id(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            raise serializers.ValidationError('A merge identifier is required.')
        return cleaned
