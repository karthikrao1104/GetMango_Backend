from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Prefetch, Q
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import generics, permissions, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from core.validators import normalize_pincode

from .models import MangoVariety, Pack, ServiceablePincode, StoreSettings
from .serializers import (
    MangoVarietyDetailSerializer,
    MangoVarietyListSerializer,
    PackSerializer,
    ServiceablePincodeSerializer,
    StoreSettingsPublicSerializer,
)


class CatalogPagination(PageNumberPagination):
    page_size = 12
    page_size_query_param = 'page_size'
    max_page_size = 48


@method_decorator(never_cache, name='dispatch')
class StoreSettingsView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        settings_obj = StoreSettings.get_solo()
        return Response(StoreSettingsPublicSerializer(settings_obj).data)


class VarietyListView(generics.ListAPIView):
    permission_classes = [permissions.AllowAny]
    serializer_class = MangoVarietyListSerializer
    pagination_class = CatalogPagination

    def get_queryset(self):
        active_packs = Pack.objects.filter(is_active=True, is_archived=False).order_by('display_order', 'weight_grams')
        qs = (
            MangoVariety.objects.filter(is_archived=False)
            .prefetch_related(Prefetch('packs', queryset=active_packs))
        )

        query = (self.request.query_params.get('q') or '').strip()
        if query:
            qs = qs.filter(
                Q(name__icontains=query)
                | Q(tagline__icontains=query)
                | Q(description__icontains=query)
                | Q(tasting_notes__icontains=query)
                | Q(season__icontains=query)
                | Q(packs__label__icontains=query)
            ).distinct()

        available = (self.request.query_params.get('available') or '').strip().lower()
        if available in ('true', '1', 'in_stock'):
            qs = qs.filter(
                is_available=True,
                packs__is_active=True,
                packs__is_archived=False,
                packs__available_stock__gt=0,
            ).distinct()
        elif available in ('false', '0', 'out_of_stock'):
            qs = qs.filter(
                Q(is_available=False)
                | ~Q(packs__is_active=True, packs__is_archived=False, packs__available_stock__gt=0)
            ).distinct()

        pack_weight = (self.request.query_params.get('pack_weight') or '').strip()
        if pack_weight.isdigit():
            weight_g = int(pack_weight)
            qs = qs.filter(
                packs__is_active=True,
                packs__is_archived=False,
                packs__weight_grams=weight_g,
            ).distinct()

        return qs

    def list(self, request, *args, **kwargs):
        queryset = list(self.filter_queryset(self.get_queryset()))
        sort = (request.query_params.get('sort') or 'featured').strip().lower()

        def min_pack_price(v):
            packs = [p for p in v.packs.all() if p.is_active and not p.is_archived]
            return min((p.price_paise for p in packs), default=10**12)

        def min_per_kg(v):
            packs = [p for p in v.packs.all() if p.is_active and not p.is_archived]
            return min((p.price_per_kg_paise for p in packs), default=10**12)

        if sort == 'price_asc':
            queryset.sort(key=lambda v: (min_pack_price(v), v.display_order, v.name.lower()))
        elif sort == 'price_desc':
            queryset.sort(key=lambda v: (-min_pack_price(v) if min_pack_price(v) < 10**12 else 10**12, v.display_order))
        elif sort == 'price_per_kg_asc':
            queryset.sort(key=lambda v: (min_per_kg(v), v.display_order, v.name.lower()))
        elif sort == 'price_per_kg_desc':
            queryset.sort(key=lambda v: (-min_per_kg(v) if min_per_kg(v) < 10**12 else 10**12, v.display_order))
        elif sort == 'name':
            queryset.sort(key=lambda v: v.name.lower())
        else:
            queryset.sort(key=lambda v: (v.display_order, v.name.lower()))

        available_weights = sorted(
            Pack.objects.filter(is_active=True, is_archived=False, variety__is_archived=False)
            .values_list('weight_grams', flat=True)
            .distinct()
        )

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            resp = self.get_paginated_response(serializer.data)
            resp.data['available_pack_weights'] = available_weights
            return resp

        serializer = self.get_serializer(queryset, many=True)
        return Response({'results': serializer.data, 'available_pack_weights': available_weights})


class VarietyDetailView(generics.RetrieveAPIView):
    permission_classes = [permissions.AllowAny]
    serializer_class = MangoVarietyDetailSerializer
    lookup_field = 'slug'

    def get_queryset(self):
        active_packs = Pack.objects.filter(is_active=True, is_archived=False).order_by('display_order', 'weight_grams')
        return (
            MangoVariety.objects.filter(is_archived=False)
            .prefetch_related(Prefetch('packs', queryset=active_packs), 'gallery_images')
        )


class PackLookupView(APIView):
    """Fetch live database details for a list of pack IDs (used for guest cart pricing)."""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        raw_ids = (request.query_params.get('ids') or '').strip()
        if not raw_ids:
            return Response({'results': []})
        ids = []
        for token in raw_ids.split(','):
            token = token.strip()
            if token.isdigit():
                ids.append(int(token))
        if not ids:
            return Response({'results': []})
        ids = ids[:50]
        packs = (
            Pack.objects.filter(id__in=ids)
            .select_related('variety')
            .order_by('variety__display_order', 'display_order', 'weight_grams')
        )
        return Response({'results': PackSerializer(packs, many=True).data})


class PincodeCheckView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, pincode):
        try:
            normalized = normalize_pincode(pincode)
        except DjangoValidationError as exc:
            return Response(
                {'code': 'invalid_pincode', 'detail': exc.messages[0], 'serviceable': False},
                status=status.HTTP_400_BAD_REQUEST,
            )

        store = StoreSettings.get_solo()
        record = ServiceablePincode.objects.filter(pincode=normalized, is_active=True).first()
        if not record:
            return Response({
                'serviceable': False,
                'pincode': normalized,
                'detail': f'We do not currently deliver to PIN code {normalized}.',
            })

        data = ServiceablePincodeSerializer(record).data
        if not data['estimated_delivery'] and store.default_delivery_estimate:
            data['estimated_delivery'] = store.default_delivery_estimate
        data['serviceable'] = True
        return Response(data)
