from django.contrib import admin
from django.db.models import Sum
from django.template.response import TemplateResponse

from accounts.models import User
from catalog.models import Pack, StoreSettings
from core.money import format_inr
from orders.models import CODStatus, Order, OrderStatus


def owner_dashboard_view(request):
    """Branded Get Mango Owner / Manager dashboard replacing the bare Django Admin index."""
    user = request.user
    can_view_orders = (
        user.is_superuser
        or user.has_perm('orders.view_order')
        or user.has_perm('orders.can_view_call_queue')
        or user.has_perm('orders.can_manage_orders')
    )
    can_view_catalog = (
        user.is_superuser
        or user.has_perm('catalog.view_pack')
        or user.has_perm('catalog.view_mangovariety')
    )

    store = StoreSettings.get_solo()

    counts = {
        'awaiting_call': 0,
        'confirmed': 0,
        'packed': 0,
        'out_for_delivery': 0,
        'delivered': 0,
        'failed_unrestocked': 0,
        'cancelled': 0,
    }
    active_orders = []
    pending_cod_display = '₹0'
    collected_cod_display = '₹0'

    if can_view_orders:
        counts = {
            'awaiting_call': Order.objects.filter(status=OrderStatus.AWAITING_CALL).count(),
            'confirmed': Order.objects.filter(status=OrderStatus.CONFIRMED).count(),
            'packed': Order.objects.filter(status=OrderStatus.PACKED).count(),
            'out_for_delivery': Order.objects.filter(status=OrderStatus.OUT_FOR_DELIVERY).count(),
            'delivered': Order.objects.filter(status=OrderStatus.DELIVERED).count(),
            'failed_unrestocked': Order.objects.filter(
                status=OrderStatus.DELIVERY_FAILED, stock_restored=False
            ).count(),
            'cancelled': Order.objects.filter(status=OrderStatus.CANCELLED).count(),
        }
        active_orders = list(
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
        pending_qs = Order.objects.filter(cod_status=CODStatus.UNCOLLECTED).exclude(
            status__in=[OrderStatus.CANCELLED, OrderStatus.DELIVERY_FAILED]
        )
        pending_total = sum(o.effective_total_paise for o in pending_qs)
        collected_total = (
            Order.objects.filter(cod_status=CODStatus.COLLECTED).aggregate(
                s=Sum('cod_collected_amount_paise')
            )['s']
            or 0
        )
        pending_cod_display = format_inr(pending_total)
        collected_cod_display = format_inr(collected_total)

    low_stock_packs = []
    if can_view_catalog:
        low_stock_packs = list(
            Pack.objects.filter(is_active=True, is_archived=False, variety__is_archived=False, available_stock__lte=3)
            .select_related('variety')
            .order_by('available_stock', 'variety__name')[:8]
        )

    user_counts = None
    if user.is_superuser:
        user_counts = {
            'owners': User.objects.filter(is_superuser=True).count(),
            'managers': User.objects.filter(is_staff=True, is_superuser=False).count(),
            'customers': User.objects.filter(is_staff=False, is_superuser=False).count(),
            'disabled': User.objects.filter(is_active=False).count(),
        }

    app_list = admin.site.get_app_list(request)
    context = {
        **admin.site.each_context(request),
        'title': 'Owner Desk' if user.is_superuser else 'Manager Desk',
        'app_list': app_list,
        'gm_store': store,
        'gm_can_view_orders': can_view_orders,
        'gm_can_view_catalog': can_view_catalog,
        'gm_counts': counts,
        'gm_active_orders': active_orders,
        'gm_pending_cod': pending_cod_display,
        'gm_collected_cod': collected_cod_display,
        'gm_low_stock_packs': low_stock_packs,
        'gm_user_counts': user_counts,
    }
    return TemplateResponse(request, 'admin/index.html', context)
