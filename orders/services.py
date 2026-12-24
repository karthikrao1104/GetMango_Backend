import hashlib
import json
import logging

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from cart.models import Cart, CartItem
from catalog.models import Pack, ServiceablePincode, StoreSettings
from core.money import format_inr, format_weight
from core.validators import normalize_indian_mobile, normalize_pincode

from .models import (
    CancelledByRole,
    CODStatus,
    Order,
    OrderEvent,
    OrderItem,
    OrderStaffNote,
    OrderStatus,
    StaffNoteKind,
    generate_order_reference,
)

logger = logging.getLogger(__name__)

QUOTE_SALT = 'getmango.checkout.quote.v1'
QUOTE_MAX_AGE_SECONDS = 900  # 15 minutes

ALLOWED_TRANSITIONS = {
    OrderStatus.AWAITING_CALL: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED},
    OrderStatus.CONFIRMED: {OrderStatus.PACKED, OrderStatus.CANCELLED},
    OrderStatus.PACKED: {OrderStatus.OUT_FOR_DELIVERY, OrderStatus.CANCELLED},
    OrderStatus.OUT_FOR_DELIVERY: {OrderStatus.DELIVERED, OrderStatus.DELIVERY_FAILED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.DELIVERY_FAILED: set(),
    OrderStatus.CANCELLED: set(),
}


class OrderServiceError(Exception):
    def __init__(self, message: str, *, code: str = 'order_error', status_code: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.extra = extra or {}


def combine_pack_items(items: list[dict]) -> dict[int, int]:
    """Combine duplicate pack IDs and verify quantities are positive integers."""
    combined: dict[int, int] = {}
    for entry in items:
        pack_id = entry.get('pack_id')
        qty = entry.get('quantity')
        if not isinstance(pack_id, int) or isinstance(pack_id, bool) or pack_id <= 0:
            raise OrderServiceError('Invalid pack selected.', code='invalid_pack', status_code=400)
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise OrderServiceError(
                'Quantity must be a positive whole number.',
                code='invalid_quantity',
                status_code=400,
            )
        if qty > 100:
            raise OrderServiceError(
                'Maximum 100 boxes per line can be requested online. Please contact us for bulk orders.',
                code='quantity_too_large',
                status_code=400,
            )
        combined[pack_id] = combined.get(pack_id, 0) + qty
        if combined[pack_id] > 100:
            raise OrderServiceError(
                'Combined quantity for a pack cannot exceed 100 boxes.',
                code='quantity_too_large',
                status_code=400,
            )
    if not combined:
        raise OrderServiceError('Add at least one mango pack before checking out.', code='empty_items', status_code=400)
    return combined


def normalize_delivery_snapshot(delivery: dict | None) -> dict:
    delivery = delivery if isinstance(delivery, dict) else {}
    errors = {}
    recipient_name = (delivery.get('recipient_name') or '').strip()
    raw_phone = (delivery.get('phone') or '').strip()
    phone = ''
    if raw_phone:
        try:
            phone = normalize_indian_mobile(raw_phone)
        except DjangoValidationError as exc:
            errors['phone'] = exc.messages[0]

    address_line1 = (delivery.get('address_line1') or '').strip()
    locality = (delivery.get('locality') or '').strip()
    landmark = (delivery.get('landmark') or '').strip()
    city = (delivery.get('city') or '').strip()
    state = (delivery.get('state') or '').strip()

    raw_pincode = (delivery.get('pincode') or '').strip()
    pincode = ''
    if raw_pincode:
        try:
            pincode = normalize_pincode(raw_pincode)
        except DjangoValidationError as exc:
            errors['pincode'] = exc.messages[0]

    delivery_note = (delivery.get('delivery_note') or '').strip()
    if len(delivery_note) > 300:
        errors['delivery_note'] = 'Delivery note must be 300 characters or fewer.'

    if errors:
        raise OrderServiceError(
            'Please check the highlighted delivery fields.',
            code='validation_error',
            status_code=400,
            extra={'fields': errors},
        )

    return {
        'recipient_name': recipient_name,
        'phone': phone,
        'address_line1': address_line1,
        'locality': locality,
        'landmark': landmark,
        'city': city,
        'state': state,
        'pincode': pincode,
        'delivery_note': delivery_note,
    }


def _quote_binding_payload(quote: dict) -> dict:
    return {
        'pincode': quote['pincode'],
        'delivery_fee_paise': quote['delivery_fee_paise'],
        'estimated_subtotal_paise': quote['estimated_subtotal_paise'],
        'estimated_total_paise': quote['estimated_total_paise'],
        'lines': [
            {
                'pack_id': line['pack_id'],
                'quantity': line['quantity'],
                'unit_price_paise': line['unit_price_paise'],
                'weight_grams': line['weight_grams'],
            }
            for line in quote['items']
        ],
    }


def build_request_fingerprint(combined_items: dict[int, int], delivery: dict) -> str:
    canonical = {
        'items': [[pid, combined_items[pid]] for pid in sorted(combined_items.keys())],
        'delivery': {
            'recipient_name': delivery['recipient_name'],
            'phone': delivery['phone'],
            'address_line1': delivery['address_line1'],
            'locality': delivery['locality'],
            'landmark': delivery['landmark'],
            'city': delivery['city'],
            'state': delivery['state'],
            'pincode': delivery['pincode'],
            'delivery_note': delivery['delivery_note'],
        },
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def sign_quote_payload(binding: dict) -> str:
    return signing.dumps(binding, salt=QUOTE_SALT)


def verify_quote_token(token: str) -> dict:
    if not token:
        raise OrderServiceError(
            'Please review the latest order estimate before placing your order.',
            code='quote_required',
            status_code=409,
        )
    try:
        return signing.loads(token, salt=QUOTE_SALT, max_age=QUOTE_MAX_AGE_SECONDS)
    except signing.SignatureExpired as exc:
        raise OrderServiceError(
            'Your price estimate has expired. Please review the updated quote and confirm again.',
            code='quote_expired',
            status_code=409,
        ) from exc
    except signing.BadSignature as exc:
        raise OrderServiceError(
            'Your price estimate could not be verified. Please review the latest quote before placing your order.',
            code='invalid_quote',
            status_code=409,
        ) from exc


def compute_quote(*, items: list[dict], pincode: str = '', lock_rows: bool = False) -> dict:
    """Authoritative server-side quote from current database records."""
    store = StoreSettings.get_solo()
    if not store.ordering_open:
        note = f' {store.harvest_status_note}' if store.harvest_status_note else ''
        raise OrderServiceError(
            f'Orders are currently paused.{note}',
            code='ordering_closed',
            status_code=409,
        )

    combined = combine_pack_items(items)
    raw_pin = (pincode or '').strip()
    normalized_pin = ''
    pin_record = None
    if raw_pin:
        try:
            normalized_pin = normalize_pincode(raw_pin)
        except DjangoValidationError as exc:
            raise OrderServiceError(
                exc.messages[0],
                code='invalid_pincode',
                status_code=400,
                extra={'fields': {'pincode': exc.messages[0]}},
            ) from exc

        pin_record = ServiceablePincode.objects.filter(pincode=normalized_pin, is_active=True).first()
        if not pin_record:
            raise OrderServiceError(
                f'We do not currently deliver to PIN code {normalized_pin}.',
                code='unserviceable_pincode',
                status_code=400,
                extra={'fields': {'pincode': f'We do not currently deliver to PIN code {normalized_pin}.'}},
            )

    pack_ids = sorted(combined.keys())
    packs_qs = Pack.objects.select_related('variety').filter(id__in=pack_ids).order_by('id')
    if lock_rows:
        packs_qs = packs_qs.select_for_update()
    packs_map = {p.id: p for p in packs_qs}

    lines = []
    subtotal_paise = 0
    total_boxes = 0
    total_weight_grams = 0

    for pid in pack_ids:
        qty = combined[pid]
        pack = packs_map.get(pid)
        if not pack or not pack.is_active or pack.is_archived or not pack.variety.is_available or pack.variety.is_archived:
            raise OrderServiceError(
                'One of the selected mango packs is no longer available. Please update your cart.',
                code='pack_unavailable',
                status_code=409,
            )
        if pack.available_stock <= 0:
            raise OrderServiceError(
                f'{pack.variety.name} ({pack.label}) is currently out of stock.',
                code='out_of_stock',
                status_code=409,
            )
        if pack.max_per_order is not None and qty > pack.max_per_order:
            raise OrderServiceError(
                f'Maximum {pack.max_per_order} box(es) of {pack.variety.name} ({pack.label}) allowed per order.',
                code='exceeds_limit',
                status_code=409,
            )
        if qty > pack.available_stock:
            raise OrderServiceError(
                f'Only {pack.available_stock} box(es) of {pack.variety.name} ({pack.label}) are currently available.',
                code='insufficient_stock',
                status_code=409,
            )

        line_total = pack.price_paise * qty
        line_weight = pack.weight_grams * qty
        subtotal_paise += line_total
        total_boxes += qty
        total_weight_grams += line_weight

        lines.append({
            'pack_id': pack.id,
            'sku': pack.sku,
            'variety_name': pack.variety.name,
            'variety_slug': pack.variety.slug,
            'label': pack.label,
            'image_url': pack.variety.primary_image_url,
            'weight_grams': pack.weight_grams,
            'weight_display': format_weight(pack.weight_grams),
            'unit_price_paise': pack.price_paise,
            'unit_price_display': format_inr(pack.price_paise),
            'quantity': qty,
            'line_total_paise': line_total,
            'line_total_display': format_inr(line_total),
            'line_weight_grams': line_weight,
            'line_weight_display': format_weight(line_weight),
            'available_stock': pack.available_stock,
        })

    delivery_fee_paise = pin_record.delivery_fee_paise if pin_record else 0
    estimated_total_paise = subtotal_paise + delivery_fee_paise

    quote = {
        'ordering_open': True,
        'pincode': pin_record.pincode if pin_record else '',
        'service_area': {
            'pincode': pin_record.pincode if pin_record else '',
            'area_name': pin_record.area_name if pin_record else '',
            'city': pin_record.city if pin_record else '',
            'state': pin_record.state if pin_record else '',
            'estimated_delivery': (
                pin_record.estimated_delivery or store.default_delivery_estimate
                if pin_record
                else store.default_delivery_estimate
            ),
        },
        'items': lines,
        'total_boxes': total_boxes,
        'total_weight_grams': total_weight_grams,
        'total_weight_display': format_weight(total_weight_grams),
        'estimated_subtotal_paise': subtotal_paise,
        'estimated_subtotal_display': format_inr(subtotal_paise),
        'delivery_fee_paise': delivery_fee_paise,
        'delivery_fee_display': format_inr(delivery_fee_paise),
        'estimated_total_paise': estimated_total_paise,
        'estimated_total_display': format_inr(estimated_total_paise),
        'payment_method': 'COD',
        'payment_label': 'Cash on Delivery',
        'nothing_to_pay_now': True,
    }
    quote['quote_token'] = sign_quote_payload(_quote_binding_payload(quote))
    return quote


def _send_owner_order_alert(order_id: int) -> None:
    """Optional post-commit email alert with reference and protected admin link only."""
    recipients = getattr(settings, 'OWNER_ALERT_EMAILS', [])
    if not recipients:
        return
    try:
        order = Order.objects.get(pk=order_id)
        base = (getattr(settings, 'PUBLIC_SITE_URL', '') or '').rstrip('/')
        admin_link = f'{base}/admin/orders/order/{order.pk}/change/' if base else f'/admin/orders/order/{order.pk}/change/'
        subject = f'Get Mango: New COD order {order.reference}'
        body = (
            f'A new Cash on Delivery order is waiting for confirmation call.\n\n'
            f'Order reference: {order.reference}\n'
            f'Boxes: {order.total_boxes} ({order.total_weight_display})\n'
            f'Estimated COD total: {order.estimated_total_display}\n'
            f'Open in owner queue (login required): {admin_link}\n'
        )
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
            fail_silently=False,
        )
    except Exception:
        logger.exception('Owner order alert email failed for order_id=%s', order_id)


def _create_unique_order_reference() -> str:
    for _ in range(10):
        ref = generate_order_reference()
        if not Order.objects.filter(reference=ref).exists():
            return ref
    return generate_order_reference() + 'X'


def place_cod_order(
    *,
    user,
    idempotency_key: str,
    items: list[dict],
    delivery: dict,
    quote_token: str,
    clear_from_cart: bool = True,
) -> tuple[Order, bool]:
    """
    Create a Cash on Delivery order atomically with idempotency, quote validation,
    row-level locking, stock decrement, immutable snapshots, and selective cart cleanup.
    Returns (order, replayed).
    """
    clean_key = (idempotency_key or '').strip()
    if not clean_key or len(clean_key) > 128:
        raise OrderServiceError(
            'Missing checkout attempt identifier. Please refresh the page and try again.',
            code='invalid_idempotency_key',
            status_code=400,
        )

    combined = combine_pack_items(items)
    normalized_delivery = normalize_delivery_snapshot(delivery)
    fingerprint = build_request_fingerprint(combined, normalized_delivery)

    # Check an existing successful attempt BEFORE checking cart state, quote expiry, or stock!
    existing = Order.objects.filter(user=user, idempotency_key=clean_key).first()
    if existing:
        if existing.request_fingerprint == fingerprint:
            return existing, True
        raise OrderServiceError(
            'This checkout attempt was already submitted with different order details. Start a new checkout attempt to place a different order.',
            code='idempotency_conflict',
            status_code=409,
        )

    # Verify signed quote token (catches missing, tampered, or expired quotes)
    try:
        signed_binding = verify_quote_token(quote_token)
    except OrderServiceError as exc:
        try:
            fresh_quote = compute_quote(items=items, pincode=normalized_delivery['pincode'], lock_rows=False)
            exc.extra['quote'] = fresh_quote
        except OrderServiceError:
            pass
        raise exc

    try:
        with transaction.atomic():
            # Lock inventory rows in ascending primary-key order inside the transaction
            fresh_quote = compute_quote(items=items, pincode=normalized_delivery['pincode'], lock_rows=True)
            fresh_binding = _quote_binding_payload(fresh_quote)
            if fresh_binding != signed_binding:
                raise OrderServiceError(
                    'Prices, delivery fee, or pack selections changed since your last estimate. Please review the updated quote and confirm again.',
                    code='price_changed',
                    status_code=409,
                    extra={'quote': fresh_quote},
                )

            # Re-check idempotency key inside transaction
            existing_locked = Order.objects.filter(user=user, idempotency_key=clean_key).first()
            if existing_locked:
                if existing_locked.request_fingerprint == fingerprint:
                    return existing_locked, True
                raise OrderServiceError(
                    'This checkout attempt was already submitted with different details.',
                    code='idempotency_conflict',
                    status_code=409,
                )

            # Guarded stock decrement in deterministic ascending pack_id order
            for line in fresh_quote['items']:
                updated = Pack.objects.filter(
                    pk=line['pack_id'],
                    available_stock__gte=line['quantity'],
                    is_active=True,
                    is_archived=False,
                ).update(available_stock=F('available_stock') - line['quantity'])
                if updated != 1:
                    raise OrderServiceError(
                        f'Only limited stock remains for {line["variety_name"]} ({line["label"]}). Please refresh your cart and try again.',
                        code='insufficient_stock',
                        status_code=409,
                    )

            order = Order.objects.create(
                reference=_create_unique_order_reference(),
                user=user,
                idempotency_key=clean_key,
                request_fingerprint=fingerprint,
                recipient_name=normalized_delivery['recipient_name'],
                phone=normalized_delivery['phone'],
                customer_email=user.email,
                address_line1=normalized_delivery['address_line1'],
                locality=normalized_delivery['locality'],
                landmark=normalized_delivery['landmark'],
                city=normalized_delivery['city'],
                state=normalized_delivery['state'],
                pincode=normalized_delivery['pincode'],
                delivery_note=normalized_delivery['delivery_note'],
                total_boxes=fresh_quote['total_boxes'],
                total_weight_grams=fresh_quote['total_weight_grams'],
                estimated_subtotal_paise=fresh_quote['estimated_subtotal_paise'],
                delivery_fee_paise=fresh_quote['delivery_fee_paise'],
                estimated_total_paise=fresh_quote['estimated_total_paise'],
                payment_method='COD',
                cod_status=CODStatus.UNCOLLECTED,
                status=OrderStatus.AWAITING_CALL,
            )

            pack_ids_ordered = []
            for line in fresh_quote['items']:
                OrderItem.objects.create(
                    order=order,
                    pack_id=line['pack_id'],
                    variety_name=line['variety_name'],
                    variety_slug=line['variety_slug'],
                    pack_label=line['label'],
                    sku=line['sku'],
                    weight_grams=line['weight_grams'],
                    quantity=line['quantity'],
                    unit_price_paise=line['unit_price_paise'],
                    line_total_paise=line['line_total_paise'],
                )
                pack_ids_ordered.append(line['pack_id'])

            OrderEvent.objects.create(
                order=order,
                actor=user,
                actor_label='Customer',
                status=OrderStatus.AWAITING_CALL,
                customer_message=(
                    'Order received (Cash on Delivery). Nothing to pay now — '
                    'our farm team will call you to confirm your order and final amount.'
                ),
            )

            # Remove only purchased pack IDs from the user's cart (preserves unrelated items on Buy now!)
            if clear_from_cart:
                cart = Cart.objects.filter(user=user).first()
                if cart:
                    CartItem.objects.filter(cart=cart, pack_id__in=pack_ids_ordered).delete()

            order_id = order.pk
            transaction.on_commit(lambda: _send_owner_order_alert(order_id))

            return order, False

    except IntegrityError as exc:
        existing_after = Order.objects.filter(user=user, idempotency_key=clean_key).first()
        if existing_after:
            if existing_after.request_fingerprint == fingerprint:
                return existing_after, True
            raise OrderServiceError(
                'This checkout attempt was already submitted with different details.',
                code='idempotency_conflict',
                status_code=409,
            ) from exc
        raise


def _lock_order(order_id: int) -> Order:
    return Order.objects.select_for_update().select_related('user').get(pk=order_id)


def _restore_stock_once(order: Order, actor, reason: str) -> bool:
    """Restore sellable pack stock at most once under the order lock."""
    if order.stock_restored:
        return False
    updated = Order.objects.filter(pk=order.pk, stock_restored=False).update(
        stock_restored=True,
        stock_restored_at=timezone.now(),
        stock_restored_by=actor if getattr(actor, 'pk', None) else None,
    )
    if updated != 1:
        return False

    order.stock_restored = True
    order.stock_restored_at = timezone.now()
    order.stock_restored_by = actor if getattr(actor, 'pk', None) else None

    items = list(order.items.order_by('pack_id'))
    pack_ids = [item.pack_id for item in items]
    list(Pack.objects.select_for_update().filter(id__in=pack_ids).order_by('id'))
    for item in items:
        Pack.objects.filter(pk=item.pack_id).update(available_stock=F('available_stock') + item.quantity)

    OrderStaffNote.objects.create(
        order=order,
        author=actor if getattr(actor, 'pk', None) else None,
        kind=StaffNoteKind.RESTOCK,
        body=reason,
    )
    return True


def _require_staff_perm(actor, perm_codename: str, label: str):
    if not actor or not actor.is_authenticated or not (actor.is_staff or actor.is_superuser):
        raise OrderServiceError('Staff access is required.', code='forbidden', status_code=403)
    if actor.is_superuser:
        return
    perms_map = getattr(actor, 'get_effective_permissions', None)
    if callable(perms_map):
        effective = perms_map()
        if perm_codename in effective:
            if effective[perm_codename]:
                return
            raise OrderServiceError(
                f'You do not have permission to {label}.',
                code='permission_denied',
                status_code=403,
            )
    if actor.has_perm(f'orders.{perm_codename}'):
        return
    raise OrderServiceError(
        f'You do not have permission to {label}.',
        code='permission_denied',
        status_code=403,
    )


def log_no_answer(*, order_id: int, actor, note: str = '') -> Order:
    _require_staff_perm(actor, 'can_manage_orders', 'log calls')
    with transaction.atomic():
        order = _lock_order(order_id)
        if order.status != OrderStatus.AWAITING_CALL:
            raise OrderServiceError(
                'Missed calls can only be logged while the order is awaiting a confirmation call.',
                code='invalid_transition',
                status_code=409,
            )
        now = timezone.now()
        order.call_attempts += 1
        order.last_call_at = now
        order.save(update_fields=['call_attempts', 'last_call_at', 'updated_at'])
        body = f'Call attempt #{order.call_attempts}: no answer.'
        if note.strip():
            body = f'{body} {note.strip()}'
        OrderStaffNote.objects.create(
            order=order,
            author=actor,
            kind=StaffNoteKind.CALL_NO_ANSWER,
            body=body,
        )
        return order


def schedule_callback(*, order_id: int, actor, callback_at, note: str = '') -> Order:
    _require_staff_perm(actor, 'can_manage_orders', 'schedule callbacks')
    if callback_at is None:
        raise OrderServiceError('Choose a callback date and time.', code='validation_error', status_code=400)
    with transaction.atomic():
        order = _lock_order(order_id)
        if order.status != OrderStatus.AWAITING_CALL:
            raise OrderServiceError(
                'Callbacks can only be scheduled while awaiting a confirmation call.',
                code='invalid_transition',
                status_code=409,
            )
        order.next_callback_at = callback_at
        order.save(update_fields=['next_callback_at', 'updated_at'])
        body = f'Callback scheduled for {timezone.localtime(callback_at).strftime("%d %b %Y, %I:%M %p")}.'
        if note.strip():
            body = f'{body} {note.strip()}'
        OrderStaffNote.objects.create(
            order=order,
            author=actor,
            kind=StaffNoteKind.CALLBACK,
            body=body,
            callback_at=callback_at,
        )
        return order


def add_staff_note(*, order_id: int, actor, body: str) -> OrderStaffNote:
    _require_staff_perm(actor, 'can_manage_orders', 'add internal notes')
    cleaned = (body or '').strip()
    if not cleaned:
        raise OrderServiceError('Enter a note before saving.', code='validation_error', status_code=400)
    with transaction.atomic():
        order = _lock_order(order_id)
        return OrderStaffNote.objects.create(
            order=order,
            author=actor,
            kind=StaffNoteKind.NOTE,
            body=cleaned,
        )


def confirm_order(
    *,
    order_id: int,
    actor,
    agreed_total_paise: int | None = None,
    price_change_reason: str = '',
    buyer_agreed: bool = False,
    staff_note: str = '',
) -> Order:
    _require_staff_perm(actor, 'can_manage_orders', 'confirm orders')
    with transaction.atomic():
        order = _lock_order(order_id)
        if order.status != OrderStatus.AWAITING_CALL:
            raise OrderServiceError(
                f'Cannot confirm an order in status "{order.get_status_display()}".',
                code='invalid_transition',
                status_code=409,
            )

        target_amount = order.estimated_total_paise if agreed_total_paise is None else int(agreed_total_paise)
        if target_amount < 0:
            raise OrderServiceError('Agreed amount cannot be negative.', code='validation_error', status_code=400)

        amount_changed = target_amount != order.estimated_total_paise
        cleaned_reason = (price_change_reason or '').strip()
        if amount_changed:
            _require_staff_perm(actor, 'can_adjust_order_price', 'change the agreed COD amount')
            if not cleaned_reason:
                raise OrderServiceError(
                    'A reason is required when the agreed COD total differs from the estimate.',
                    code='reason_required',
                    status_code=400,
                )
            if not buyer_agreed:
                raise OrderServiceError(
                    'Confirm that the buyer agreed to the updated total by phone.',
                    code='buyer_agreement_required',
                    status_code=400,
                )

        now = timezone.now()
        order.status = OrderStatus.CONFIRMED
        order.agreed_total_paise = target_amount
        order.confirmed_buyer_agreed = True if amount_changed else bool(buyer_agreed or True)
        order.price_change_reason = cleaned_reason if amount_changed else ''
        order.confirmed_at = now
        order.next_callback_at = None
        order.last_call_at = now
        order.call_attempts += 1
        order.save(update_fields=[
            'status',
            'agreed_total_paise',
            'confirmed_buyer_agreed',
            'price_change_reason',
            'confirmed_at',
            'next_callback_at',
            'last_call_at',
            'call_attempts',
            'updated_at',
        ])

        if amount_changed:
            customer_msg = (
                f'Order confirmed by phone. Agreed Cash on Delivery total: {format_inr(target_amount)} '
                f'(original estimate was {format_inr(order.estimated_total_paise)}).'
            )
            OrderStaffNote.objects.create(
                order=order,
                author=actor,
                kind=StaffNoteKind.PRICE_ADJUSTMENT,
                body=(
                    f'Agreed COD total updated from {format_inr(order.estimated_total_paise)} '
                    f'to {format_inr(target_amount)} (buyer agreed by phone). Reason: {cleaned_reason}'
                ),
            )
        else:
            customer_msg = (
                f'Order confirmed by phone. Agreed Cash on Delivery total: {format_inr(target_amount)}.'
            )
            OrderStaffNote.objects.create(
                order=order,
                author=actor,
                kind=StaffNoteKind.STATUS_CHANGE,
                body=f'Order confirmed at estimate {format_inr(target_amount)}.' + (f' {staff_note.strip()}' if staff_note.strip() else ''),
            )

        if amount_changed and staff_note.strip():
            OrderStaffNote.objects.create(
                order=order,
                author=actor,
                kind=StaffNoteKind.NOTE,
                body=staff_note.strip(),
            )

        OrderEvent.objects.create(
            order=order,
            actor=actor,
            actor_label='Get Mango team',
            status=OrderStatus.CONFIRMED,
            customer_message=customer_msg,
        )
        return order


def advance_order_status(*, order_id: int, actor, new_status: str, staff_note: str = '') -> Order:
    _require_staff_perm(actor, 'can_manage_orders', 'update order status')
    if new_status not in (OrderStatus.PACKED, OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED):
        raise OrderServiceError('Unsupported status transition.', code='invalid_transition', status_code=400)

    with transaction.atomic():
        order = _lock_order(order_id)
        if new_status not in ALLOWED_TRANSITIONS.get(order.status, set()):
            raise OrderServiceError(
                f'Cannot move order from "{order.get_status_display()}" to "{OrderStatus(new_status).label}".',
                code='invalid_transition',
                status_code=409,
            )
        now = timezone.now()
        order.status = new_status
        update_fields = ['status', 'updated_at']
        if new_status == OrderStatus.PACKED:
            order.packed_at = now
            update_fields.append('packed_at')
            customer_msg = 'Your mangoes have been packed and are getting ready for dispatch.'
        elif new_status == OrderStatus.OUT_FOR_DELIVERY:
            order.dispatched_at = now
            update_fields.append('dispatched_at')
            customer_msg = (
                f'Your order is out for delivery. Please keep {format_inr(order.effective_total_paise)} '
                'ready for Cash on Delivery.'
            )
        else:
            order.delivered_at = now
            update_fields.append('delivered_at')
            # Delivery alone must NOT silently mark COD collected!
            customer_msg = 'Your order has been delivered. Thank you for ordering from Get Mango!'

        order.save(update_fields=update_fields)
        OrderEvent.objects.create(
            order=order,
            actor=actor,
            actor_label='Get Mango team',
            status=new_status,
            customer_message=customer_msg,
        )
        note_text = f'Status changed to {OrderStatus(new_status).label}.'
        if staff_note.strip():
            note_text = f'{note_text} {staff_note.strip()}'
        OrderStaffNote.objects.create(
            order=order,
            author=actor,
            kind=StaffNoteKind.STATUS_CHANGE,
            body=note_text,
        )
        return order


def cancel_order(*, order_id: int, actor, by_customer: bool, reason: str = '') -> Order:
    cleaned_reason = (reason or '').strip()
    if by_customer:
        if not actor or not actor.is_authenticated:
            raise OrderServiceError('Authentication required.', code='authentication_required', status_code=401)
    else:
        _require_staff_perm(actor, 'can_manage_orders', 'cancel orders')
        if not cleaned_reason:
            raise OrderServiceError('Enter a reason for cancelling this order.', code='reason_required', status_code=400)

    with transaction.atomic():
        order = _lock_order(order_id)
        if by_customer:
            if order.user_id != actor.id:
                raise OrderServiceError('Order not found.', code='not_found', status_code=404)
            if order.status != OrderStatus.AWAITING_CALL:
                raise OrderServiceError(
                    'This order can no longer be cancelled online because it has already been confirmed.',
                    code='cannot_cancel',
                    status_code=409,
                )
        else:
            if order.status not in (OrderStatus.AWAITING_CALL, OrderStatus.CONFIRMED, OrderStatus.PACKED):
                raise OrderServiceError(
                    f'Cannot cancel an order in status "{order.get_status_display()}". Use delivery failure handling after dispatch.',
                    code='invalid_transition',
                    status_code=409,
                )

        now = timezone.now()
        order.status = OrderStatus.CANCELLED
        order.cod_status = CODStatus.CANCELLED
        order.cancelled_by_role = CancelledByRole.CUSTOMER if by_customer else CancelledByRole.STAFF
        order.cancellation_reason = cleaned_reason
        order.cancelled_at = now
        order.next_callback_at = None
        order.save(update_fields=[
            'status',
            'cod_status',
            'cancelled_by_role',
            'cancellation_reason',
            'cancelled_at',
            'next_callback_at',
            'updated_at',
        ])

        _restore_stock_once(
            order,
            actor,
            f'Sellable stock restored after {"customer" if by_customer else "staff"} cancellation.'
            + (f' Reason: {cleaned_reason}' if cleaned_reason else ''),
        )

        if by_customer:
            OrderEvent.objects.create(
                order=order,
                actor=actor,
                actor_label='Customer',
                status=OrderStatus.CANCELLED,
                customer_message='Order cancelled by customer before confirmation call.',
            )
            OrderStaffNote.objects.create(
                order=order,
                author=actor,
                kind=StaffNoteKind.CANCELLATION,
                body='Cancelled by customer while awaiting call.' + (f' Note: {cleaned_reason}' if cleaned_reason else ''),
            )
        else:
            OrderEvent.objects.create(
                order=order,
                actor=actor,
                actor_label='Get Mango team',
                status=OrderStatus.CANCELLED,
                customer_message='This order was cancelled before dispatch. No Cash on Delivery payment is due.',
            )
            OrderStaffNote.objects.create(
                order=order,
                author=actor,
                kind=StaffNoteKind.CANCELLATION,
                body=f'Cancelled by staff. Reason: {cleaned_reason}',
            )
        return order


def mark_delivery_failed(*, order_id: int, actor, reason: str) -> Order:
    """Record a failed delivery WITHOUT silently restocking perishable mangoes."""
    _require_staff_perm(actor, 'can_manage_orders', 'mark delivery failed')
    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise OrderServiceError('Enter what happened on the failed delivery attempt.', code='reason_required', status_code=400)

    with transaction.atomic():
        order = _lock_order(order_id)
        if order.status != OrderStatus.OUT_FOR_DELIVERY:
            raise OrderServiceError(
                'Only orders out for delivery can be marked as delivery failed.',
                code='invalid_transition',
                status_code=409,
            )
        now = timezone.now()
        order.status = OrderStatus.DELIVERY_FAILED
        order.failed_at = now
        order.save(update_fields=['status', 'failed_at', 'updated_at'])

        OrderEvent.objects.create(
            order=order,
            actor=actor,
            actor_label='Get Mango team',
            status=OrderStatus.DELIVERY_FAILED,
            customer_message='Delivery could not be completed. Our team will follow up with you.',
        )
        OrderStaffNote.objects.create(
            order=order,
            author=actor,
            kind=StaffNoteKind.DELIVERY_FAILED,
            body=(
                f'Delivery failed — stock NOT restocked pending inspection of perishable fruit. '
                f'Reason: {cleaned_reason}'
            ),
        )
        return order


def restock_failed_delivery(*, order_id: int, actor, reason: str) -> Order:
    """Explicit staff-reviewed restock for intact perishable returns after failed delivery."""
    _require_staff_perm(actor, 'can_restock_failed_delivery', 'restock returned orders')
    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise OrderServiceError(
            'Enter inspection notes confirming the returned packs are intact and sellable.',
            code='reason_required',
            status_code=400,
        )

    with transaction.atomic():
        order = _lock_order(order_id)
        if order.status != OrderStatus.DELIVERY_FAILED:
            raise OrderServiceError(
                'Manual restock review applies only to failed deliveries.',
                code='invalid_transition',
                status_code=409,
            )
        if order.stock_restored:
            raise OrderServiceError('Stock has already been restored for this order.', code='already_restocked', status_code=409)
        _restore_stock_once(order, actor, f'Manual post-inspection restock: {cleaned_reason}')
        return order


def record_cod_collection(*, order_id: int, actor, amount_paise: int, note: str = '') -> Order:
    _require_staff_perm(actor, 'can_collect_cod', 'record Cash on Delivery collection')
    if amount_paise is None or int(amount_paise) < 0:
        raise OrderServiceError('Enter a valid collected amount.', code='validation_error', status_code=400)
    amount_paise = int(amount_paise)

    with transaction.atomic():
        order = _lock_order(order_id)
        if order.status not in (OrderStatus.DELIVERED, OrderStatus.OUT_FOR_DELIVERY):
            raise OrderServiceError(
                'Cash collection can only be recorded for orders out for delivery or delivered.',
                code='invalid_state',
                status_code=409,
            )
        if order.cod_status == CODStatus.COLLECTED:
            raise OrderServiceError('COD payment has already been recorded for this order.', code='already_collected', status_code=409)
        if order.cod_status == CODStatus.CANCELLED:
            raise OrderServiceError('Cannot collect payment for a cancelled order.', code='cancelled_order', status_code=409)

        now = timezone.now()
        order.cod_status = CODStatus.COLLECTED
        order.cod_collected_amount_paise = amount_paise
        order.cod_collected_at = now
        order.cod_collected_by = actor
        order.cod_collection_note = (note or '').strip()
        order.save(update_fields=[
            'cod_status',
            'cod_collected_amount_paise',
            'cod_collected_at',
            'cod_collected_by',
            'cod_collection_note',
            'updated_at',
        ])
        body = f'COD collected: {format_inr(amount_paise)}.'
        if order.cod_collection_note:
            body = f'{body} {order.cod_collection_note}'
        OrderStaffNote.objects.create(
            order=order,
            author=actor,
            kind=StaffNoteKind.COD_COLLECTION,
            body=body,
        )
        OrderEvent.objects.create(
            order=order,
            actor=actor,
            actor_label='Get Mango team',
            status=order.status,
            customer_message=f'Cash on Delivery payment received: {format_inr(amount_paise)}.',
        )
        return order
