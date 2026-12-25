import json

from django.db import IntegrityError, transaction
from django.db.models import Count, ProtectedError, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.managers_group import ensure_managers_group
from accounts.models import User, UserRole
from catalog.models import MangoVariety, Pack, ServiceablePincode, StoreSettings
from core.money import format_inr, rupees_to_paise
from core.validators import validate_image_upload
from orders.models import CODStatus, Order, OrderItem, OrderStatus
from orders.services import (
    OrderServiceError,
    add_staff_note,
    advance_order_status,
    cancel_order,
    confirm_order,
    log_no_answer,
    mark_delivery_failed,
    record_cod_collection,
    restock_failed_delivery,
    schedule_callback,
)

from .permissions import CanManageCatalog, CanViewCustomers, IsConsoleStaff, IsSuperAdminOnly
from .serializers import (
    CreateManagerSerializer,
    ManagePackSerializer,
    ManagePincodeSerializer,
    ManageStoreSettingsSerializer,
    ManageVarietySerializer,
    OrderingStatusSerializer,
    StaffOrderDetailSerializer,
    StaffOrderSummarySerializer,
    TeamUserSerializer,
    UpdateTeamUserSerializer,
)


class ManagePagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


@method_decorator(never_cache, name='dispatch')
class ManageOverviewView(APIView):
    permission_classes = [IsConsoleStaff]

    def get(self, request):
        user = request.user
        perms = user.get_effective_permissions()
        store = StoreSettings.get_solo()

        counts = {
            'awaiting_call': Order.objects.filter(status=OrderStatus.AWAITING_CALL).count(),
            'confirmed': Order.objects.filter(status=OrderStatus.CONFIRMED).count(),
            'packed': Order.objects.filter(status=OrderStatus.PACKED).count(),
            'out_for_delivery': Order.objects.filter(status=OrderStatus.OUT_FOR_DELIVERY).count(),
            'delivered': Order.objects.filter(status=OrderStatus.DELIVERED).count(),
            'delivery_failed': Order.objects.filter(status=OrderStatus.DELIVERY_FAILED).count(),
            'cancelled': Order.objects.filter(status=OrderStatus.CANCELLED).count(),
            'all': Order.objects.count(),
        }

        pending_qs = Order.objects.filter(cod_status=CODStatus.UNCOLLECTED).exclude(
            status__in=[OrderStatus.CANCELLED, OrderStatus.DELIVERY_FAILED]
        )
        pending_paise = sum(o.effective_total_paise for o in pending_qs)
        collected_paise = (
            Order.objects.filter(cod_status=CODStatus.COLLECTED).aggregate(
                s=Sum('cod_collected_amount_paise')
            )['s']
            or 0
        )

        active_orders = (
            Order.objects.filter(
                status__in=[
                    OrderStatus.AWAITING_CALL,
                    OrderStatus.CONFIRMED,
                    OrderStatus.PACKED,
                    OrderStatus.OUT_FOR_DELIVERY,
                ]
            )
            .prefetch_related('items')
            .order_by('created_at', 'id')[:12]
        )

        low_stock_packs = []
        if perms.get('can_manage_catalog'):
            low_stock = (
                Pack.objects.filter(
                    is_active=True,
                    is_archived=False,
                    variety__is_archived=False,
                    available_stock__lte=3,
                )
                .select_related('variety')
                .order_by('available_stock', 'variety__name')[:10]
            )
            low_stock_packs = ManagePackSerializer(low_stock, many=True).data

        team_counts = None
        if user.is_superuser:
            team_counts = {
                'admins': User.objects.filter(is_superuser=True).count(),
                'managers': User.objects.filter(is_staff=True, is_superuser=False).count(),
                'customers': User.objects.filter(is_staff=False, is_superuser=False).count(),
                'disabled': User.objects.filter(is_active=False).count(),
            }

        customer_count = (
            User.objects.filter(is_staff=False, is_superuser=False).count()
            if perms.get('can_view_customers')
            else None
        )

        return Response({
            'ordering_open': store.ordering_open,
            'harvest_status_note': store.harvest_status_note,
            'show_sample_notice': store.show_sample_notice,
            'counts': counts,
            'pending_cod_paise': pending_paise,
            'pending_cod_display': format_inr(pending_paise),
            'collected_cod_paise': collected_paise,
            'collected_cod_display': format_inr(collected_paise),
            'customer_count': customer_count,
            'team_counts': team_counts,
            'low_stock_packs': low_stock_packs,
            'active_orders': StaffOrderSummarySerializer(active_orders, many=True).data,
        })


@method_decorator(never_cache, name='dispatch')
class ManageOrderListView(APIView):
    permission_classes = [IsConsoleStaff]

    def get(self, request):
        status_filter = (request.query_params.get('status') or 'ALL').strip().upper()
        cod_filter = (request.query_params.get('cod_status') or '').strip().upper()
        q = (request.query_params.get('q') or '').strip()

        qs = Order.objects.prefetch_related('items')
        if status_filter and status_filter != 'ALL':
            qs = qs.filter(status=status_filter)
        if cod_filter in (CODStatus.UNCOLLECTED, CODStatus.COLLECTED, CODStatus.CANCELLED):
            qs = qs.filter(cod_status=cod_filter)
        if q:
            qs = qs.filter(
                Q(reference__icontains=q)
                | Q(phone__icontains=q)
                | Q(recipient_name__icontains=q)
                | Q(customer_email__icontains=q)
                | Q(pincode__icontains=q)
                | Q(city__icontains=q)
            )

        if status_filter == OrderStatus.AWAITING_CALL:
            qs = qs.order_by('created_at', 'id')
        else:
            qs = qs.order_by('-created_at', '-id')

        counts = {
            'ALL': Order.objects.count(),
            'AWAITING_CALL': Order.objects.filter(status=OrderStatus.AWAITING_CALL).count(),
            'CONFIRMED': Order.objects.filter(status=OrderStatus.CONFIRMED).count(),
            'PACKED': Order.objects.filter(status=OrderStatus.PACKED).count(),
            'OUT_FOR_DELIVERY': Order.objects.filter(status=OrderStatus.OUT_FOR_DELIVERY).count(),
            'DELIVERED': Order.objects.filter(status=OrderStatus.DELIVERED).count(),
            'DELIVERY_FAILED': Order.objects.filter(status=OrderStatus.DELIVERY_FAILED).count(),
            'CANCELLED': Order.objects.filter(status=OrderStatus.CANCELLED).count(),
        }

        paginator = ManagePagination()
        page = paginator.paginate_queryset(qs, request)
        serializer = StaffOrderSummarySerializer(page, many=True)
        resp = paginator.get_paginated_response(serializer.data)
        resp.data['counts'] = counts
        return resp


@method_decorator(never_cache, name='dispatch')
class ManageOrderDetailView(APIView):
    permission_classes = [IsConsoleStaff]

    def get(self, request, reference):
        order = get_object_or_404(
            Order.objects.prefetch_related('items', 'events', 'staff_notes__author'),
            reference=reference,
        )
        return Response(StaffOrderDetailSerializer(order).data)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManageOrderActionView(APIView):
    permission_classes = [IsConsoleStaff]

    def post(self, request, reference):
        order = get_object_or_404(Order, reference=reference)
        action = (request.data.get('action') or '').strip()
        note = str(request.data.get('note') or '')
        reason = str(request.data.get('reason') or '')

        try:
            if action == 'no_answer':
                log_no_answer(order_id=order.pk, actor=request.user, note=note)
            elif action == 'schedule_callback':
                raw_dt = str(request.data.get('callback_at') or '').strip()
                parsed = parse_datetime(raw_dt)
                if parsed is not None and timezone.is_naive(parsed):
                    parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
                schedule_callback(order_id=order.pk, actor=request.user, callback_at=parsed, note=note)
            elif action == 'confirm':
                raw_inr = str(request.data.get('agreed_total_inr') or '').strip()
                agreed_paise = None
                if raw_inr:
                    try:
                        agreed_paise = rupees_to_paise(raw_inr)
                    except Exception as exc:
                        raise OrderServiceError('Enter a valid amount in rupees.', code='validation_error') from exc
                confirm_order(
                    order_id=order.pk,
                    actor=request.user,
                    agreed_total_paise=agreed_paise,
                    price_change_reason=str(request.data.get('price_change_reason') or ''),
                    buyer_agreed=bool(request.data.get('buyer_agreed')),
                    staff_note=note,
                )
            elif action == 'pack':
                advance_order_status(order_id=order.pk, actor=request.user, new_status=OrderStatus.PACKED, staff_note=note)
            elif action == 'dispatch':
                advance_order_status(order_id=order.pk, actor=request.user, new_status=OrderStatus.OUT_FOR_DELIVERY, staff_note=note)
            elif action == 'deliver':
                advance_order_status(order_id=order.pk, actor=request.user, new_status=OrderStatus.DELIVERED, staff_note=note)
            elif action == 'cancel':
                cancel_order(order_id=order.pk, actor=request.user, by_customer=False, reason=reason)
            elif action == 'delivery_failed':
                mark_delivery_failed(order_id=order.pk, actor=request.user, reason=reason)
            elif action == 'restock_failed':
                restock_failed_delivery(order_id=order.pk, actor=request.user, reason=reason)
            elif action == 'collect_cod':
                raw_inr = str(request.data.get('collected_amount_inr') or '').strip()
                try:
                    amount_paise = rupees_to_paise(raw_inr)
                except Exception as exc:
                    raise OrderServiceError('Enter a valid collected amount in rupees.', code='validation_error') from exc
                record_cod_collection(order_id=order.pk, actor=request.user, amount_paise=amount_paise, note=note)
            elif action == 'add_note':
                add_staff_note(order_id=order.pk, actor=request.user, body=note)
            else:
                return Response({'code': 'invalid_action', 'detail': 'Unknown order action.'}, status=status.HTTP_400_BAD_REQUEST)
        except OrderServiceError as exc:
            body = {'code': exc.code, 'detail': exc.message}
            body.update(exc.extra)
            return Response(body, status=exc.status_code)

        refreshed = Order.objects.prefetch_related('items', 'events', 'staff_notes__author').get(pk=order.pk)
        return Response({'order': StaffOrderDetailSerializer(refreshed).data})


@method_decorator(never_cache, name='dispatch')
class ManageCustomersView(APIView):
    permission_classes = [CanViewCustomers]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        qs = (
            User.objects.filter(is_staff=False, is_superuser=False)
            .annotate(
                order_count=Count('orders'),
                total_estimated_paise=Sum('orders__estimated_total_paise'),
            )
            .order_by('-date_joined')
        )
        if q:
            qs = qs.filter(
                Q(email__icontains=q) | Q(full_name__icontains=q) | Q(default_phone__icontains=q)
            )
        results = []
        for u in qs[:200]:
            total_paise = u.total_estimated_paise or 0
            results.append({
                'id': u.id,
                'email': u.email,
                'full_name': u.full_name,
                'default_phone': u.default_phone,
                'is_active': u.is_active,
                'order_count': u.order_count,
                'total_value_paise': total_paise,
                'total_value_display': format_inr(total_paise),
                'joined_display': timezone.localtime(u.date_joined).strftime('%d %b %Y'),
            })
        return Response({'results': results, 'total': qs.count()})


@method_decorator(never_cache, name='dispatch')
class ManageCatalogOverviewView(APIView):
    permission_classes = [CanManageCatalog]

    def get(self, request):
        varieties = MangoVariety.objects.prefetch_related('packs').order_by('display_order', 'name')
        pincodes = ServiceablePincode.objects.all().order_by('pincode')
        return Response({
            'varieties': ManageVarietySerializer(varieties, many=True).data,
            'pincodes': ManagePincodeSerializer(pincodes, many=True).data,
        })


def _parse_pack_payload(data: dict) -> tuple[dict | None, str | None]:
    """Validate pack creation fields shared by standalone pack and variety+pack creation."""
    sku = (data.get('sku') or '').strip().upper()
    label = (data.get('label') or '').strip()
    if not sku or not label:
        return None, 'SKU and pack label are required.'
    if len(sku) > 64 or len(label) > 80:
        return None, 'Use up to 64 characters for the SKU and 80 for the label.'
    try:
        weight_grams = int(data.get('weight_grams') or 0)
        price_paise = rupees_to_paise(data.get('price_inr') or 0)
        available_stock = int(data.get('available_stock') or 0)
        max_raw = data.get('max_per_order')
        max_per_order = int(max_raw) if max_raw not in (None, '') else None
    except Exception:
        return None, 'Enter valid numeric weight, price, and stock.'
    if weight_grams <= 0 or price_paise <= 0 or available_stock < 0:
        return None, 'Weight and price must be positive; stock cannot be negative.'
    if max_per_order is not None and max_per_order <= 0:
        return None, 'Max per order must be positive or blank.'

    raw_active = data.get('is_active', True)
    is_active = raw_active if isinstance(raw_active, bool) else str(raw_active).lower() in ('true', '1', 'yes', 'on')

    return {
        'sku': sku,
        'label': label,
        'weight_grams': weight_grams,
        'price_paise': price_paise,
        'available_stock': available_stock,
        'max_per_order': max_per_order,
        'fruit_count_note': (data.get('fruit_count_note') or '').strip()[:120],
        'is_active': is_active,
    }, None


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManageVarietyCreateView(APIView):
    permission_classes = [CanManageCatalog]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        name = (request.data.get('name') or '').strip()
        if len(name) < 2:
            return Response({'detail': 'Enter a variety name.'}, status=status.HTTP_400_BAD_REQUEST)
        raw_slug = (request.data.get('slug') or slugify(name)).strip()
        if not raw_slug:
            return Response({'detail': 'Enter a valid variety name or slug.'}, status=status.HTTP_400_BAD_REQUEST)
        if MangoVariety.objects.filter(slug=raw_slug).exists():
            return Response({'detail': f'Slug "{raw_slug}" already exists.'}, status=status.HTTP_400_BAD_REQUEST)

        # Parse optional initial packs (JSON string from FormData or list from JSON body)
        raw_packs = request.data.get('packs')
        parsed_packs = []
        if raw_packs not in (None, ''):
            if isinstance(raw_packs, str):
                try:
                    raw_packs_list = json.loads(raw_packs)
                except ValueError:
                    return Response({'detail': 'Packs data must be valid JSON.'}, status=status.HTTP_400_BAD_REQUEST)
            else:
                raw_packs_list = raw_packs
            if not isinstance(raw_packs_list, list):
                return Response({'detail': 'Packs must be a list.'}, status=status.HTTP_400_BAD_REQUEST)

            seen_skus = set()
            for idx, entry in enumerate(raw_packs_list):
                if not isinstance(entry, dict):
                    return Response({'detail': f'Pack #{idx + 1} is invalid.'}, status=status.HTTP_400_BAD_REQUEST)
                pack_fields, err = _parse_pack_payload(entry)
                if err:
                    return Response({'detail': f'Pack #{idx + 1}: {err}'}, status=status.HTTP_400_BAD_REQUEST)
                if pack_fields['sku'] in seen_skus:
                    return Response(
                        {'detail': f'Duplicate SKU "{pack_fields["sku"]}" in your packs list.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if Pack.objects.filter(sku=pack_fields['sku']).exists():
                    return Response(
                        {'detail': f'SKU "{pack_fields["sku"]}" already exists.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                seen_skus.add(pack_fields['sku'])
                pack_fields['display_order'] = idx + 1
                parsed_packs.append(pack_fields)

        image = request.FILES.get('image')
        if image:
            validate_image_upload(image)

        try:
            with transaction.atomic():
                variety = MangoVariety.objects.create(
                    slug=raw_slug,
                    name=name,
                    tagline=(request.data.get('tagline') or '').strip(),
                    description=(request.data.get('description') or name).strip(),
                    tasting_notes=(request.data.get('tasting_notes') or '').strip(),
                    ripening_notes=(request.data.get('ripening_notes') or '').strip(),
                    season=(request.data.get('season') or '').strip(),
                    image=image,
                    image_alt=(request.data.get('image_alt') or f'{name} mangoes').strip(),
                    is_available=str(request.data.get('is_available', 'true')).lower() in ('true', '1', 'yes', 'on'),
                    is_sample=False,
                )
                for pack_fields in parsed_packs:
                    Pack.objects.create(variety=variety, is_sample=False, **pack_fields)
        except IntegrityError:
            return Response(
                {'detail': 'Could not save variety and packs due to a duplicate slug or SKU.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        variety = MangoVariety.objects.prefetch_related('packs').get(pk=variety.pk)
        return Response(ManageVarietySerializer(variety).data, status=status.HTTP_201_CREATED)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManageVarietyUpdateView(APIView):
    permission_classes = [CanManageCatalog]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def patch(self, request, pk):
        variety = get_object_or_404(MangoVariety, pk=pk)
        for field in ('name', 'tagline', 'description', 'tasting_notes', 'ripening_notes', 'season', 'image_alt'):
            if field in request.data:
                setattr(variety, field, str(request.data.get(field) or '').strip())
        for bool_field in ('is_available', 'is_archived', 'is_sample'):
            if bool_field in request.data:
                val = request.data.get(bool_field)
                parsed = val if isinstance(val, bool) else str(val).lower() in ('true', '1', 'yes', 'on')
                setattr(variety, bool_field, parsed)
        if 'image' in request.FILES:
            img = request.FILES['image']
            validate_image_upload(img)
            variety.image = img
        variety.save()
        return Response(ManageVarietySerializer(variety).data)

    def delete(self, request, pk):
        variety = get_object_or_404(MangoVariety, pk=pk)
        if OrderItem.objects.filter(pack__variety=variety).exists():
            return Response(
                {
                    'code': 'linked_to_orders',
                    'detail': (
                        f'"{variety.name}" has packs linked to past orders and cannot be permanently deleted. '
                        'Use Hide instead to remove it from the customer storefront.'
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        try:
            with transaction.atomic():
                variety.packs.all().delete()
                variety.delete()
        except ProtectedError:
            return Response(
                {
                    'code': 'linked_to_orders',
                    'detail': (
                        f'"{variety.name}" is linked to past orders and cannot be permanently deleted. '
                        'Use Hide instead to remove it from the customer storefront.'
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManagePackCreateView(APIView):
    permission_classes = [CanManageCatalog]

    def post(self, request):
        variety_id = request.data.get('variety')
        variety = get_object_or_404(MangoVariety, pk=variety_id)
        pack_fields, err = _parse_pack_payload(request.data)
        if err:
            return Response({'detail': err}, status=status.HTTP_400_BAD_REQUEST)

        sku = pack_fields.pop('sku')
        pack, created = Pack.objects.get_or_create(
            sku=sku,
            defaults={
                'variety': variety,
                'is_sample': False,
                **pack_fields,
            },
        )
        if not created:
            return Response({'detail': f'SKU "{sku}" already exists.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(ManagePackSerializer(pack).data, status=status.HTTP_201_CREATED)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManagePackUpdateView(APIView):
    permission_classes = [CanManageCatalog]

    def patch(self, request, pk):
        pack = get_object_or_404(Pack, pk=pk)
        if 'label' in request.data:
            pack.label = str(request.data.get('label') or '').strip()
        if 'fruit_count_note' in request.data:
            pack.fruit_count_note = str(request.data.get('fruit_count_note') or '').strip()
        if 'price_inr' in request.data:
            try:
                p = rupees_to_paise(request.data.get('price_inr'))
                if p <= 0:
                    raise ValueError()
                pack.price_paise = p
            except Exception:
                return Response({'detail': 'Enter a valid positive price in rupees.'}, status=status.HTTP_400_BAD_REQUEST)
        if 'available_stock' in request.data:
            try:
                s = int(request.data.get('available_stock'))
                if s < 0:
                    raise ValueError()
                pack.available_stock = s
            except Exception:
                return Response({'detail': 'Stock must be 0 or higher.'}, status=status.HTTP_400_BAD_REQUEST)
        if 'max_per_order' in request.data:
            raw = request.data.get('max_per_order')
            if raw in (None, ''):
                pack.max_per_order = None
            else:
                try:
                    m = int(raw)
                    if m <= 0:
                        raise ValueError()
                    pack.max_per_order = m
                except Exception:
                    return Response({'detail': 'Max per order must be positive or blank.'}, status=status.HTTP_400_BAD_REQUEST)
        for bool_field in ('is_active', 'is_archived', 'is_sample'):
            if bool_field in request.data:
                pack.__setattr__(bool_field, bool(request.data.get(bool_field)))
        pack.save()
        return Response(ManagePackSerializer(pack).data)

    def delete(self, request, pk):
        pack = get_object_or_404(Pack, pk=pk)
        if OrderItem.objects.filter(pack=pack).exists():
            return Response(
                {
                    'code': 'linked_to_orders',
                    'detail': (
                        f'Pack "{pack.sku}" is linked to past orders and cannot be permanently deleted. '
                        'Use Hide instead to remove it from the customer storefront.'
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        try:
            pack.delete()
        except ProtectedError:
            return Response(
                {
                    'code': 'linked_to_orders',
                    'detail': (
                        f'Pack "{pack.sku}" is linked to past orders and cannot be permanently deleted. '
                        'Use Hide instead to remove it from the customer storefront.'
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManagePincodeListCreateView(APIView):
    permission_classes = [CanManageCatalog]

    def get(self, request):
        pincodes = ServiceablePincode.objects.all().order_by('pincode')
        return Response({'results': ManagePincodeSerializer(pincodes, many=True).data})

    def post(self, request):
        serializer = ManagePincodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pin = serializer.save(is_sample=False)
        return Response(ManagePincodeSerializer(pin).data, status=status.HTTP_201_CREATED)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManagePincodeUpdateView(APIView):
    permission_classes = [CanManageCatalog]

    def patch(self, request, pk):
        pin = get_object_or_404(ServiceablePincode, pk=pk)
        serializer = ManagePincodeSerializer(pin, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(ManagePincodeSerializer(pin).data)

    def delete(self, request, pk):
        pin = get_object_or_404(ServiceablePincode, pk=pk)
        pin.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@method_decorator(never_cache, name='dispatch')
class ManageOrderingStatusView(APIView):
    """Allow both Managers and Admins to open or pause customer order sessions."""
    permission_classes = [IsConsoleStaff]

    def get(self, request):
        store = StoreSettings.get_solo()
        return Response(OrderingStatusSerializer(store).data)

    @method_decorator(csrf_protect)
    def patch(self, request):
        store = StoreSettings.get_solo()
        serializer = OrderingStatusSerializer(store, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(OrderingStatusSerializer(store).data)


@method_decorator(never_cache, name='dispatch')
class ManageStoreSettingsView(APIView):
    permission_classes = [IsSuperAdminOnly]

    def get(self, request):
        store = StoreSettings.get_solo()
        return Response(ManageStoreSettingsSerializer(store).data)

    @method_decorator(csrf_protect)
    def patch(self, request):
        store = StoreSettings.get_solo()
        serializer = ManageStoreSettingsSerializer(store, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(ManageStoreSettingsSerializer(store).data)


@method_decorator(never_cache, name='dispatch')
class ManageTeamListCreateView(APIView):
    """Super Admin ONLY: view all accounts by role and create new Manager accounts without customer collisions."""
    permission_classes = [IsSuperAdminOnly]

    def get(self, request):
        role = (request.query_params.get('role') or 'ALL').strip().upper()
        q = (request.query_params.get('q') or '').strip()

        qs = User.objects.annotate(order_count=Count('orders')).order_by('-date_joined')
        if role == 'ADMIN':
            qs = qs.filter(is_superuser=True)
        elif role == 'MANAGER':
            qs = qs.filter(is_staff=True, is_superuser=False)
        elif role == 'CUSTOMER':
            qs = qs.filter(is_staff=False, is_superuser=False)
        elif role == 'DISABLED':
            qs = qs.filter(is_active=False)

        if q:
            qs = qs.filter(
                Q(email__icontains=q) | Q(full_name__icontains=q) | Q(default_phone__icontains=q)
            )

        counts = {
            'ALL': User.objects.count(),
            'ADMIN': User.objects.filter(is_superuser=True).count(),
            'MANAGER': User.objects.filter(is_staff=True, is_superuser=False).count(),
            'CUSTOMER': User.objects.filter(is_staff=False, is_superuser=False).count(),
            'DISABLED': User.objects.filter(is_active=False).count(),
        }
        return Response({
            'results': TeamUserSerializer(qs[:200], many=True).data,
            'counts': counts,
        })

    @method_decorator(csrf_protect)
    def post(self, request):
        serializer = CreateManagerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            with transaction.atomic():
                group = ensure_managers_group()
                manager = User.objects.create_user(
                    email=data['email'],
                    password=data['password'],
                    full_name=data['full_name'],
                    default_phone=data['default_phone'],
                    role=UserRole.MANAGER,
                    is_staff=True,
                    is_superuser=False,
                    can_adjust_order_price=data['can_adjust_order_price'],
                    can_collect_cod=data['can_collect_cod'],
                    can_restock_failed_delivery=data['can_restock_failed_delivery'],
                    can_view_customers=data['can_view_customers'],
                    can_manage_catalog=data['can_manage_catalog'],
                )
                manager.groups.add(group)
        except IntegrityError:
            return Response(
                {
                    'code': 'email_exists',
                    'detail': 'That email address is already registered. Use a separate email for the manager account.',
                    'fields': {'email': ['That email address is already registered.']},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'user': TeamUserSerializer(manager).data,
                'detail': f'Manager account created for {manager.email}. They sign in on the same /login page.',
            },
            status=status.HTTP_201_CREATED,
        )


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ManageTeamUpdateView(APIView):
    """Super Admin ONLY: update manager capability flags or enable/disable non-superuser accounts."""
    permission_classes = [IsSuperAdminOnly]

    def patch(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        serializer = UpdateTeamUserSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if target.is_superuser or target.pk == request.user.pk:
            if 'is_active' in data and not data['is_active']:
                return Response(
                    {'detail': 'Admin (superuser) accounts cannot be disabled here.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if 'full_name' in data:
            target.full_name = data['full_name'].strip()
        if 'default_phone' in data:
            target.default_phone = data['default_phone']
        if 'is_active' in data and not target.is_superuser:
            target.is_active = data['is_active']

        if not target.is_superuser and (target.is_staff or target.role == UserRole.MANAGER):
            for flag in (
                'can_adjust_order_price',
                'can_collect_cod',
                'can_restock_failed_delivery',
                'can_view_customers',
                'can_manage_catalog',
            ):
                if flag in data:
                    setattr(target, flag, data[flag])

        target.save()
        return Response(TeamUserSerializer(target).data)
