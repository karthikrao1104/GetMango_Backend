from django import forms
from django.contrib import admin, messages
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html

from core.money import format_inr, paise_to_rupees_str, rupees_to_paise

from .models import CODStatus, Order, OrderEvent, OrderItem, OrderStaffNote, OrderStatus
from .services import (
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


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    readonly_fields = (
        'variety_name',
        'pack_label',
        'sku',
        'weight_display',
        'quantity',
        'unit_price_display',
        'line_total_display',
    )
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


class OrderEventInline(admin.TabularInline):
    model = OrderEvent
    extra = 0
    can_delete = False
    readonly_fields = ('created_at', 'actor_label', 'status', 'customer_message')
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


class OrderStaffNoteInline(admin.TabularInline):
    model = OrderStaffNote
    extra = 0
    can_delete = False
    readonly_fields = ('created_at', 'author', 'kind', 'body', 'callback_at')
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


class VarietyFilter(admin.SimpleListFilter):
    title = 'mango variety'
    parameter_name = 'variety'

    def lookups(self, request, model_admin):
        slugs = (
            OrderItem.objects.values_list('variety_slug', 'variety_name')
            .distinct()
            .order_by('variety_name')
        )
        return [(s, n) for s, n in slugs]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(items__variety_slug=self.value()).distinct()
        return queryset


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        'reference',
        'created_at_ist',
        'recipient_name',
        'phone_link',
        'total_boxes_weight',
        'estimate_display',
        'agreed_display',
        'status_badge',
        'cod_badge',
        'pincode',
    )
    list_filter = ('status', 'cod_status', 'created_at', 'pincode', VarietyFilter)
    search_fields = ('reference', 'phone', 'recipient_name', 'customer_email', 'pincode', 'city')
    date_hierarchy = 'created_at'
    ordering = ('-created_at',)
    actions = None  # Disable raw bulk actions to prevent bypassing lifecycle locks
    inlines = (OrderItemInline, OrderEventInline, OrderStaffNoteInline)
    change_form_template = 'admin/orders/order/change_form.html'

    # Keep all core financial, snapshot, and state fields read-only so raw admin POSTs cannot bypass rules.
    readonly_fields = (
        'reference',
        'user',
        'status',
        'payment_method',
        'cod_status',
        'recipient_name',
        'phone',
        'customer_email',
        'address_line1',
        'locality',
        'landmark',
        'city',
        'state',
        'pincode',
        'delivery_note',
        'total_boxes',
        'total_weight_grams',
        'estimated_subtotal_paise',
        'delivery_fee_paise',
        'estimated_total_paise',
        'agreed_total_paise',
        'confirmed_buyer_agreed',
        'price_change_reason',
        'cod_collected_amount_paise',
        'cod_collected_at',
        'cod_collected_by',
        'cod_collection_note',
        'call_attempts',
        'last_call_at',
        'next_callback_at',
        'stock_restored',
        'stock_restored_at',
        'stock_restored_by',
        'cancelled_by_role',
        'cancellation_reason',
        'created_at',
        'confirmed_at',
        'packed_at',
        'dispatched_at',
        'delivered_at',
        'failed_at',
        'cancelled_at',
        'idempotency_key',
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        # All state mutations go through the explicit action endpoint below.
        messages.info(
            request,
            'Order records are protected from direct field edits. Use the workflow action buttons on the order page.',
        )

    def get_urls(self):
        custom = [
            path(
                'call-queue/',
                self.admin_site.admin_view(self.call_queue_view),
                name='orders_order_call_queue',
            ),
            path(
                '<int:object_id>/workflow/',
                self.admin_site.admin_view(self.order_workflow_action_view),
                name='orders_order_workflow',
            ),
        ]
        return custom + super().get_urls()

    @admin.display(description='Placed (IST)', ordering='created_at')
    def created_at_ist(self, obj):
        return timezone.localtime(obj.created_at).strftime('%d %b, %I:%M %p')

    @admin.display(description='Phone')
    def phone_link(self, obj):
        return format_html('<a href="tel:{}" class="gm-tel-link">{}</a>', obj.phone, obj.phone)

    @admin.display(description='Boxes / Wt')
    def total_boxes_weight(self, obj):
        return f'{obj.total_boxes} · {obj.total_weight_display}'

    @admin.display(description='Estimate', ordering='estimated_total_paise')
    def estimate_display(self, obj):
        return format_inr(obj.estimated_total_paise)

    @admin.display(description='Agreed', ordering='agreed_total_paise')
    def agreed_display(self, obj):
        return format_inr(obj.agreed_total_paise) if obj.agreed_total_paise is not None else '—'

    @admin.display(description='Status', ordering='status')
    def status_badge(self, obj):
        return format_html('<span class="gm-badge gm-status-{}">{}</span>', obj.status.lower(), obj.get_status_display())

    @admin.display(description='COD', ordering='cod_status')
    def cod_badge(self, obj):
        return format_html('<span class="gm-badge gm-cod-{}">{}</span>', obj.cod_status.lower(), obj.get_cod_status_display())

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        pending_cod = (
            Order.objects.filter(cod_status=CODStatus.UNCOLLECTED)
            .exclude(status__in=[OrderStatus.CANCELLED, OrderStatus.DELIVERY_FAILED])
        )
        pending_total = sum(o.effective_total_paise for o in pending_cod)
        collected_total = (
            Order.objects.filter(cod_status=CODStatus.COLLECTED).aggregate(s=Sum('cod_collected_amount_paise'))['s'] or 0
        )
        extra_context['gm_queue_count'] = Order.objects.filter(status=OrderStatus.AWAITING_CALL).count()
        extra_context['gm_pending_cod_display'] = format_inr(pending_total)
        extra_context['gm_collected_cod_display'] = format_inr(collected_total)
        return super().changelist_view(request, extra_context=extra_context)

    def change_view(self, request, object_id, form_url='', extra_context=None):
        order = get_object_or_404(
            Order.objects.prefetch_related('items', 'events', 'staff_notes__author'),
            pk=object_id,
        )
        user = request.user
        eff = user.get_effective_permissions() if hasattr(user, 'get_effective_permissions') else {}
        can_manage = user.is_superuser or bool(eff.get('can_manage_orders')) or user.has_perm('orders.can_manage_orders')
        can_adjust_price = user.is_superuser or bool(eff.get('can_adjust_order_price'))
        can_collect = user.is_superuser or bool(eff.get('can_collect_cod'))
        can_restock = user.is_superuser or bool(eff.get('can_restock_failed_delivery'))

        extra_context = extra_context or {}
        extra_context.update({
            'gm_order': order,
            'gm_items': list(order.items.all()),
            'gm_events': list(order.events.all().order_by('-created_at', '-id')),
            'gm_staff_notes': list(order.staff_notes.all().select_related('author')),
            'gm_effective_rupees': paise_to_rupees_str(order.effective_total_paise),
            'gm_estimate_rupees': paise_to_rupees_str(order.estimated_total_paise),
            'gm_estimate_display': format_inr(order.estimated_total_paise),
            'gm_subtotal_display': format_inr(order.estimated_subtotal_paise),
            'gm_delivery_fee_display': format_inr(order.delivery_fee_paise),
            'gm_agreed_display': format_inr(order.agreed_total_paise) if order.agreed_total_paise is not None else '',
            'gm_collected_display': format_inr(order.cod_collected_amount_paise) if order.cod_collected_amount_paise is not None else '',
            'gm_effective_display': format_inr(order.effective_total_paise),
            'gm_can_manage': can_manage,
            'gm_can_adjust_price': can_adjust_price,
            'gm_can_collect': can_collect,
            'gm_can_restock': can_restock,
            'gm_workflow_url': reverse('admin:orders_order_workflow', args=[order.pk]),
            'gm_queue_url': reverse('admin:orders_order_call_queue'),
            'show_save': False,
            'show_save_and_continue': False,
            'show_save_and_add_another': False,
            'show_delete': False,
        })
        return super().change_view(request, object_id, form_url, extra_context=extra_context)

    def call_queue_view(self, request):
        if not (
            request.user.is_superuser
            or request.user.has_perm('orders.can_view_call_queue')
            or request.user.has_perm('orders.can_manage_orders')
            or request.user.has_perm('orders.view_order')
        ):
            messages.error(request, 'You do not have permission to view the orders board.')
            return redirect('admin:index')

        q = (request.GET.get('q') or '').strip()
        status_tab = (request.GET.get('status') or OrderStatus.AWAITING_CALL).strip().upper()
        valid_tabs = {
            OrderStatus.AWAITING_CALL,
            OrderStatus.CONFIRMED,
            OrderStatus.PACKED,
            OrderStatus.OUT_FOR_DELIVERY,
            OrderStatus.DELIVERED,
            OrderStatus.DELIVERY_FAILED,
            OrderStatus.CANCELLED,
            'ALL',
        }
        if status_tab not in valid_tabs:
            status_tab = OrderStatus.AWAITING_CALL

        queue_qs = Order.objects.prefetch_related('items')
        if status_tab == OrderStatus.AWAITING_CALL:
            # Oldest waiting first so buyers waiting longest get called first
            queue_qs = queue_qs.filter(status=OrderStatus.AWAITING_CALL).order_by('created_at', 'id')
        elif status_tab == 'ALL':
            queue_qs = queue_qs.order_by('-created_at', '-id')
        else:
            queue_qs = queue_qs.filter(status=status_tab).order_by('-created_at', '-id')

        if q:
            queue_qs = queue_qs.filter(
                Q(reference__icontains=q)
                | Q(phone__icontains=q)
                | Q(recipient_name__icontains=q)
                | Q(customer_email__icontains=q)
                | Q(pincode__icontains=q)
            )
        orders_list = list(queue_qs[:150])

        pending_cod_orders = (
            Order.objects.filter(cod_status=CODStatus.UNCOLLECTED)
            .exclude(status__in=[OrderStatus.CANCELLED, OrderStatus.DELIVERY_FAILED])
        )
        pending_cod_total = sum(o.effective_total_paise for o in pending_cod_orders)
        collected_cod_total = (
            Order.objects.filter(cod_status=CODStatus.COLLECTED).aggregate(s=Sum('cod_collected_amount_paise'))['s'] or 0
        )

        active_counts = {
            'awaiting_call': Order.objects.filter(status=OrderStatus.AWAITING_CALL).count(),
            'confirmed': Order.objects.filter(status=OrderStatus.CONFIRMED).count(),
            'packed': Order.objects.filter(status=OrderStatus.PACKED).count(),
            'out_for_delivery': Order.objects.filter(status=OrderStatus.OUT_FOR_DELIVERY).count(),
            'delivered': Order.objects.filter(status=OrderStatus.DELIVERED).count(),
            'failed': Order.objects.filter(status=OrderStatus.DELIVERY_FAILED).count(),
            'cancelled': Order.objects.filter(status=OrderStatus.CANCELLED).count(),
            'all': Order.objects.count(),
        }
        tab_labels = {
            'AWAITING_CALL': f'Orders to call ({len(orders_list)})',
            'CONFIRMED': f'Confirmed orders ({len(orders_list)})',
            'PACKED': f'Packed orders ({len(orders_list)})',
            'OUT_FOR_DELIVERY': f'Out for delivery ({len(orders_list)})',
            'DELIVERED': f'Delivered orders ({len(orders_list)})',
            'DELIVERY_FAILED': f'Delivery failed ({len(orders_list)})',
            'CANCELLED': f'Cancelled orders ({len(orders_list)})',
            'ALL': f'All orders ({len(orders_list)})',
        }

        context = {
            **self.admin_site.each_context(request),
            'title': tab_labels.get(status_tab, 'Orders board'),
            'orders': orders_list,
            'search_q': q,
            'status_tab': status_tab,
            'pending_cod_display': format_inr(pending_cod_total),
            'collected_cod_display': format_inr(collected_cod_total),
            'active_counts': active_counts,
        }
        return render(request, 'admin/orders/call_queue.html', context)

    def order_workflow_action_view(self, request, object_id):
        order_url = reverse('admin:orders_order_change', args=[object_id])
        if request.method != 'POST':
            return redirect(order_url)

        action = (request.POST.get('gm_action') or '').strip()
        try:
            if action == 'no_answer':
                log_no_answer(order_id=object_id, actor=request.user, note=request.POST.get('note', ''))
                messages.success(request, 'Logged missed call. Order stays in the call queue.')
            elif action == 'schedule_callback':
                raw_dt = (request.POST.get('callback_at') or '').strip()
                parsed = parse_datetime(raw_dt)
                if parsed is not None and timezone.is_naive(parsed):
                    parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
                schedule_callback(
                    order_id=object_id,
                    actor=request.user,
                    callback_at=parsed,
                    note=request.POST.get('note', ''),
                )
                messages.success(request, 'Callback time saved.')
            elif action == 'confirm':
                raw_amount = (request.POST.get('agreed_total_inr') or '').strip()
                agreed_paise = None
                if raw_amount:
                    try:
                        agreed_paise = rupees_to_paise(raw_amount)
                    except Exception as exc:
                        raise OrderServiceError('Enter a valid amount in rupees.', code='validation_error') from exc
                confirm_order(
                    order_id=object_id,
                    actor=request.user,
                    agreed_total_paise=agreed_paise,
                    price_change_reason=request.POST.get('price_change_reason', ''),
                    buyer_agreed=request.POST.get('buyer_agreed') == 'on',
                    staff_note=request.POST.get('note', ''),
                )
                messages.success(request, 'Order confirmed.')
            elif action == 'pack':
                advance_order_status(
                    order_id=object_id,
                    actor=request.user,
                    new_status=OrderStatus.PACKED,
                    staff_note=request.POST.get('note', ''),
                )
                messages.success(request, 'Order marked as Packed.')
            elif action == 'dispatch':
                advance_order_status(
                    order_id=object_id,
                    actor=request.user,
                    new_status=OrderStatus.OUT_FOR_DELIVERY,
                    staff_note=request.POST.get('note', ''),
                )
                messages.success(request, 'Order marked Out for delivery.')
            elif action == 'deliver':
                advance_order_status(
                    order_id=object_id,
                    actor=request.user,
                    new_status=OrderStatus.DELIVERED,
                    staff_note=request.POST.get('note', ''),
                )
                messages.success(request, 'Order marked Delivered. Record COD cash separately once received.')
            elif action == 'cancel':
                cancel_order(
                    order_id=object_id,
                    actor=request.user,
                    by_customer=False,
                    reason=request.POST.get('reason', ''),
                )
                messages.success(request, 'Order cancelled and sellable stock restored once.')
            elif action == 'delivery_failed':
                mark_delivery_failed(
                    order_id=object_id,
                    actor=request.user,
                    reason=request.POST.get('reason', ''),
                )
                messages.warning(
                    request,
                    'Marked as delivery failed. Stock was NOT restocked automatically pending fruit inspection.',
                )
            elif action == 'restock_failed':
                restock_failed_delivery(
                    order_id=object_id,
                    actor=request.user,
                    reason=request.POST.get('reason', ''),
                )
                messages.success(request, 'Returned stock inspected and restored once.')
            elif action == 'collect_cod':
                raw_amount = (request.POST.get('collected_amount_inr') or '').strip()
                try:
                    amount_paise = rupees_to_paise(raw_amount)
                except Exception as exc:
                    raise OrderServiceError('Enter a valid collected amount in rupees.', code='validation_error') from exc
                record_cod_collection(
                    order_id=object_id,
                    actor=request.user,
                    amount_paise=amount_paise,
                    note=request.POST.get('note', ''),
                )
                messages.success(request, f'Recorded Cash on Delivery collection of {format_inr(amount_paise)}.')
            elif action == 'add_note':
                add_staff_note(order_id=object_id, actor=request.user, body=request.POST.get('note', ''))
                messages.success(request, 'Private staff note saved.')
            else:
                messages.error(request, 'Unknown order action.')
        except OrderServiceError as exc:
            messages.error(request, exc.message)

        return redirect(order_url)


@admin.register(OrderStaffNote)
class OrderStaffNoteAdmin(admin.ModelAdmin):
    list_display = ('order', 'kind', 'author', 'created_at', 'short_body')
    list_filter = ('kind', 'created_at')
    search_fields = ('order__reference', 'body')
    readonly_fields = ('order', 'kind', 'author', 'body', 'callback_at', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Note')
    def short_body(self, obj):
        return obj.body[:90]
