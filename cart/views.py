from django.db import IntegrityError, transaction
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.models import Pack

from .models import Cart, CartItem, CartMergeRecord
from .serializers import (
    CartItemAddSerializer,
    CartItemUpdateSerializer,
    CartMergeSerializer,
    serialize_cart_state,
)


def _get_or_create_cart(user) -> Cart:
    cart, _ = Cart.objects.get_or_create(user=user)
    return cart


def _max_allowed_for_pack(pack: Pack) -> int:
    if pack.max_per_order is not None:
        return min(pack.available_stock, pack.max_per_order)
    return pack.available_stock


@method_decorator(never_cache, name='dispatch')
class CartDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        cart = _get_or_create_cart(request.user)
        return Response(serialize_cart_state(cart))

    @method_decorator(csrf_protect)
    def delete(self, request):
        cart = _get_or_create_cart(request.user)
        cart.items.all().delete()
        return Response(serialize_cart_state(cart))


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class CartItemAddView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = CartItemAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pack_id = serializer.validated_data['pack_id']
        qty = serializer.validated_data['quantity']

        with transaction.atomic():
            cart = _get_or_create_cart(request.user)
            pack = Pack.objects.select_related('variety').filter(pk=pack_id).first()
            if not pack or not pack.is_active or pack.is_archived or not pack.variety.is_available or pack.variety.is_archived:
                return Response(
                    {'code': 'pack_unavailable', 'detail': 'This pack is currently unavailable.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if pack.available_stock <= 0:
                return Response(
                    {'code': 'out_of_stock', 'detail': 'This pack is currently out of stock.'},
                    status=status.HTTP_409_CONFLICT,
                )

            existing = CartItem.objects.select_for_update().filter(cart=cart, pack=pack).first()
            new_qty = (existing.quantity if existing else 0) + qty
            max_allowed = _max_allowed_for_pack(pack)
            if new_qty > max_allowed:
                msg = (
                    f'Only {max_allowed} box(es) of {pack.variety.name} ({pack.label}) can be ordered right now.'
                )
                return Response(
                    {'code': 'exceeds_stock', 'detail': msg, 'max_allowed': max_allowed},
                    status=status.HTTP_409_CONFLICT,
                )

            if existing:
                existing.quantity = new_qty
                existing.save(update_fields=['quantity', 'updated_at'])
            else:
                CartItem.objects.create(cart=cart, pack=pack, quantity=new_qty)

        return Response(serialize_cart_state(cart))


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class CartItemDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, pack_id):
        serializer = CartItemUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        qty = serializer.validated_data['quantity']

        with transaction.atomic():
            cart = _get_or_create_cart(request.user)
            item = CartItem.objects.select_related('pack', 'pack__variety').filter(cart=cart, pack_id=pack_id).first()
            if not item:
                return Response(
                    {'code': 'not_found', 'detail': 'Item not found in your cart.'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            pack = item.pack
            if not pack.is_orderable:
                return Response(
                    {'code': 'pack_unavailable', 'detail': 'This pack is currently unavailable. Please remove it.'},
                    status=status.HTTP_409_CONFLICT,
                )
            max_allowed = _max_allowed_for_pack(pack)
            if qty > max_allowed:
                return Response(
                    {
                        'code': 'exceeds_stock',
                        'detail': f'Only {max_allowed} box(es) of {pack.variety.name} ({pack.label}) are available.',
                        'max_allowed': max_allowed,
                    },
                    status=status.HTTP_409_CONFLICT,
                )
            item.quantity = qty
            item.save(update_fields=['quantity', 'updated_at'])

        return Response(serialize_cart_state(cart))

    def delete(self, request, pack_id):
        cart = _get_or_create_cart(request.user)
        CartItem.objects.filter(cart=cart, pack_id=pack_id).delete()
        return Response(serialize_cart_state(cart))


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class CartMergeView(APIView):
    """Idempotently merge a guest cart into the authenticated user's server cart."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = CartMergeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        merge_id = serializer.validated_data['merge_id']
        entries = serializer.validated_data['items']

        # Combine duplicate pack_ids in incoming payload first
        combined: dict[int, int] = {}
        for entry in entries:
            pid = entry['pack_id']
            combined[pid] = combined.get(pid, 0) + entry['quantity']

        warnings = []
        with transaction.atomic():
            cart = _get_or_create_cart(request.user)
            try:
                with transaction.atomic():
                    CartMergeRecord.objects.create(user=request.user, merge_id=merge_id)
            except IntegrityError:
                data = serialize_cart_state(cart)
                data['already_merged'] = True
                data['warnings'] = []
                return Response(data)

            if combined:
                packs_map = {
                    p.id: p
                    for p in Pack.objects.select_related('variety').filter(id__in=combined.keys())
                }
                for pid in sorted(combined.keys()):
                    incoming_qty = combined[pid]
                    pack = packs_map.get(pid)
                    if not pack:
                        warnings.append('A pack from your saved cart is no longer listed.')
                        continue
                    existing = CartItem.objects.select_for_update().filter(cart=cart, pack=pack).first()
                    target_qty = (existing.quantity if existing else 0) + incoming_qty

                    if not pack.is_active or pack.is_archived or not pack.variety.is_available or pack.variety.is_archived:
                        warnings.append(f'{pack.variety.name} ({pack.label}) is currently unavailable.')
                    elif pack.available_stock == 0:
                        warnings.append(f'{pack.variety.name} ({pack.label}) is currently out of stock.')
                    else:
                        max_allowed = _max_allowed_for_pack(pack)
                        if target_qty > max_allowed:
                            warnings.append(
                                f'{pack.variety.name} ({pack.label}): requested {target_qty}, '
                                f'but only {max_allowed} available right now.'
                            )

                    if existing:
                        existing.quantity = target_qty
                        existing.save(update_fields=['quantity', 'updated_at'])
                    else:
                        CartItem.objects.create(cart=cart, pack=pack, quantity=target_qty)

        data = serialize_cart_state(cart)
        data['already_merged'] = False
        data['warnings'] = warnings
        return Response(data)
