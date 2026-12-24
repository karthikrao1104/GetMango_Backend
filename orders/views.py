from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from rest_framework import generics, permissions, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from core.ratelimit import enforce_rate_limit

from .models import Order
from .serializers import (
    FORBIDDEN_CLIENT_FIELDS,
    CheckoutPlaceSerializer,
    OrderDetailCustomerSerializer,
    OrderSummaryCustomerSerializer,
    QuoteRequestSerializer,
)
from .services import OrderServiceError, cancel_order, compute_quote, place_cod_order


def _find_tampered_fields(payload) -> list[str]:
    found = set()
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in FORBIDDEN_CLIENT_FIELDS:
                found.add(key)
            if isinstance(value, (dict, list)):
                found.update(_find_tampered_fields(value))
    elif isinstance(payload, list):
        for entry in payload:
            found.update(_find_tampered_fields(entry))
    return sorted(found)


def _service_error_response(exc: OrderServiceError) -> Response:
    body = {'code': exc.code, 'detail': exc.message}
    body.update(exc.extra)
    return Response(body, status=exc.status_code)


class OrderPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 50


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class CheckoutQuoteView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        tampered = _find_tampered_fields(request.data)
        if tampered:
            return Response(
                {
                    'code': 'tampered_fields',
                    'detail': 'Prices, fees, and order totals are calculated on the server and cannot be supplied by the client.',
                    'rejected_fields': tampered,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = QuoteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            quote = compute_quote(
                items=serializer.validated_data['items'],
                pincode=serializer.validated_data['pincode'],
                lock_rows=False,
            )
        except OrderServiceError as exc:
            return _service_error_response(exc)
        return Response(quote)


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class CheckoutPlaceOrderView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        enforce_rate_limit(request, scope='order_create', limit=20, window_seconds=3600, extra_key=str(request.user.pk))

        tampered = _find_tampered_fields(request.data)
        if tampered:
            return Response(
                {
                    'code': 'tampered_fields',
                    'detail': 'Prices, totals, payment status, and order status cannot be supplied by the client.',
                    'rejected_fields': tampered,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = CheckoutPlaceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            order, replayed = place_cod_order(
                user=request.user,
                idempotency_key=serializer.validated_data['idempotency_key'],
                items=serializer.validated_data['items'],
                delivery=serializer.validated_data['delivery'],
                quote_token=serializer.validated_data.get('quote_token', ''),
                clear_from_cart=serializer.validated_data.get('clear_from_cart', True),
            )
        except OrderServiceError as exc:
            return _service_error_response(exc)

        order = Order.objects.prefetch_related('items', 'events').get(pk=order.pk)
        return Response(
            {
                'order': OrderDetailCustomerSerializer(order).data,
                'replayed': replayed,
            },
            status=status.HTTP_200_OK if replayed else status.HTTP_201_CREATED,
        )


@method_decorator(never_cache, name='dispatch')
class CheckoutAttemptRecoveryView(APIView):
    """Recover a saved order by idempotency key after a dropped network response."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, idempotency_key):
        order = (
            Order.objects.filter(user=request.user, idempotency_key=idempotency_key)
            .prefetch_related('items', 'events')
            .first()
        )
        if not order:
            return Response(
                {'found': False, 'detail': 'No saved order was found for this checkout attempt yet.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response({'found': True, 'order': OrderDetailCustomerSerializer(order).data})


@method_decorator(never_cache, name='dispatch')
class OrderListView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = OrderSummaryCustomerSerializer
    pagination_class = OrderPagination

    def get_queryset(self):
        return (
            Order.objects.filter(user=self.request.user)
            .prefetch_related('items')
            .order_by('-created_at', '-id')
        )


@method_decorator(never_cache, name='dispatch')
class OrderDetailView(generics.RetrieveAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = OrderDetailCustomerSerializer
    lookup_field = 'reference'

    def get_queryset(self):
        return (
            Order.objects.filter(user=self.request.user)
            .prefetch_related('items', 'events')
        )


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class OrderCancelView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, reference):
        order = Order.objects.filter(user=request.user, reference=reference).first()
        if not order:
            return Response({'code': 'not_found', 'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        reason = (request.data.get('reason') or '').strip()[:300]
        try:
            updated = cancel_order(order_id=order.pk, actor=request.user, by_customer=True, reason=reason)
        except OrderServiceError as exc:
            return _service_error_response(exc)
        updated = Order.objects.prefetch_related('items', 'events').get(pk=updated.pk)
        return Response({'order': OrderDetailCustomerSerializer(updated).data})
