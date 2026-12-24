from django import forms
from django.contrib import admin, messages
from django.contrib.auth import password_validation
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils.html import format_html

from core.validators import normalize_email_address, normalize_indian_mobile

from .managers_group import MANAGERS_GROUP_NAME, ensure_managers_group
from .models import Address, User


class CreateManagerForm(forms.Form):
    full_name = forms.CharField(
        label='Manager full name',
        max_length=150,
        widget=forms.TextInput(attrs={'placeholder': 'e.g., Kiran Reddy', 'autocomplete': 'name'}),
    )
    email = forms.EmailField(
        label='Manager email address',
        max_length=254,
        help_text='Must be separate from any customer account email so customer and manager accounts never collide.',
        widget=forms.EmailInput(attrs={'placeholder': 'manager@example.com', 'autocomplete': 'off'}),
    )
    default_phone = forms.CharField(
        label='Mobile number (optional)',
        max_length=20,
        required=False,
        widget=forms.TextInput(attrs={'placeholder': '+91 98765 43210', 'autocomplete': 'tel'}),
    )
    password1 = forms.CharField(
        label='Password',
        strip=False,
        help_text='At least 8 characters. Avoid common or all-numeric passwords.',
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )
    password2 = forms.CharField(
        label='Confirm password',
        strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )

    def clean_full_name(self):
        cleaned = (self.cleaned_data.get('full_name') or '').strip()
        if len(cleaned) < 2:
            raise forms.ValidationError('Enter the manager’s full name.')
        return cleaned

    def clean_email(self):
        normalized = normalize_email_address(self.cleaned_data.get('email', ''))
        if not normalized:
            raise forms.ValidationError('Enter a valid email address.')
        existing = User.objects.filter(email=normalized).first()
        if existing is not None:
            if not existing.is_staff and not existing.is_superuser:
                raise forms.ValidationError(
                    'This email already belongs to a customer account. '
                    'Use a separate email for the manager account so customer and manager accounts never collide.'
                )
            raise forms.ValidationError(
                'An admin or manager account already exists with this email address.'
            )
        return normalized

    def clean_default_phone(self):
        raw = (self.cleaned_data.get('default_phone') or '').strip()
        if not raw:
            return ''
        try:
            return normalize_indian_mobile(raw)
        except DjangoValidationError as exc:
            raise forms.ValidationError(exc.messages[0])

    def clean(self):
        cleaned = super().clean()
        pw1 = cleaned.get('password1')
        pw2 = cleaned.get('password2')
        if pw1 and pw2 and pw1 != pw2:
            self.add_error('password2', 'Passwords do not match.')
        elif pw1:
            temp_user = User(
                email=cleaned.get('email') or '',
                full_name=cleaned.get('full_name') or '',
            )
            try:
                password_validation.validate_password(pw1, user=temp_user)
            except DjangoValidationError as exc:
                self.add_error('password1', list(exc.messages))
        return cleaned


class RoleFilter(admin.SimpleListFilter):
    title = 'account role'
    parameter_name = 'role'

    def lookups(self, request, model_admin):
        return (
            ('owner', 'Owner (Superuser)'),
            ('manager', 'Manager (Staff)'),
            ('customer', 'Customer'),
        )

    def queryset(self, request, queryset):
        val = self.value()
        if val == 'owner':
            return queryset.filter(is_superuser=True)
        if val == 'manager':
            return queryset.filter(is_staff=True, is_superuser=False)
        if val == 'customer':
            return queryset.filter(is_staff=False, is_superuser=False)
        return queryset


class AddressInline(admin.StackedInline):
    model = Address
    extra = 0
    fields = (
        'label',
        'recipient_name',
        'phone',
        'address_line1',
        'locality',
        'landmark',
        'city',
        'state',
        'pincode',
        'delivery_note',
        'is_default',
    )


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ('-date_joined',)
    list_display = ('email', 'full_name', 'role_badge', 'default_phone', 'is_active', 'date_joined')
    list_filter = (RoleFilter, 'is_active')
    search_fields = ('email', 'full_name', 'default_phone')
    inlines = (AddressInline,)

    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Profile', {'fields': ('full_name', 'default_phone')}),
        (
            'Permissions',
            {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')},
        ),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )
    add_fieldsets = (
        (
            None,
            {
                'classes': ('wide',),
                'fields': ('email', 'full_name', 'default_phone', 'password1', 'password2', 'is_staff'),
            },
        ),
    )

    @admin.display(description='Role', ordering='is_staff')
    def role_badge(self, obj):
        if obj.is_superuser:
            return format_html('<span class="gm-badge {}">{}</span>', 'gm-status-delivered', 'Owner')
        if obj.is_staff:
            return format_html('<span class="gm-badge {}">{}</span>', 'gm-status-confirmed', 'Manager')
        return format_html('<span class="gm-badge {}">{}</span>', 'gm-cod-uncollected', 'Customer')

    def get_urls(self):
        custom = [
            path(
                'control-panel/',
                self.admin_site.admin_view(self.user_control_panel_view),
                name='accounts_user_control_panel',
            ),
            path(
                '<int:user_id>/toggle-active/',
                self.admin_site.admin_view(self.toggle_user_active_view),
                name='accounts_user_toggle_active',
            ),
            path(
                'create-manager/',
                self.admin_site.admin_view(self.create_manager_view),
                name='accounts_user_create_manager',
            ),
        ]
        return custom + super().get_urls()

    def user_control_panel_view(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied('Only the owner (superuser) can manage accounts.')

        role = (request.GET.get('role') or 'all').strip().lower()
        q = (request.GET.get('q') or '').strip()

        users_qs = User.objects.annotate(order_count=Count('orders')).order_by('-date_joined')
        if role == 'owner':
            users_qs = users_qs.filter(is_superuser=True)
        elif role == 'manager':
            users_qs = users_qs.filter(is_staff=True, is_superuser=False)
        elif role == 'customer':
            users_qs = users_qs.filter(is_staff=False, is_superuser=False)
        elif role == 'disabled':
            users_qs = users_qs.filter(is_active=False)

        if q:
            users_qs = users_qs.filter(
                Q(email__icontains=q) | Q(full_name__icontains=q) | Q(default_phone__icontains=q)
            )

        counts = {
            'all': User.objects.count(),
            'owner': User.objects.filter(is_superuser=True).count(),
            'manager': User.objects.filter(is_staff=True, is_superuser=False).count(),
            'customer': User.objects.filter(is_staff=False, is_superuser=False).count(),
            'disabled': User.objects.filter(is_active=False).count(),
        }
        context = {
            **self.admin_site.each_context(request),
            'title': 'Users & Managers',
            'users': list(users_qs[:150]),
            'role_filter': role,
            'search_q': q,
            'counts': counts,
        }
        return render(request, 'admin/accounts/user/control_panel.html', context)

    def toggle_user_active_view(self, request, user_id):
        if not request.user.is_superuser:
            raise PermissionDenied('Only the owner (superuser) can change account access.')
        panel_url = reverse('admin:accounts_user_control_panel')
        if request.method != 'POST':
            return redirect(panel_url)

        target = get_object_or_404(User, pk=user_id)
        if target.pk == request.user.pk or target.is_superuser:
            messages.error(request, 'Owner (superuser) accounts cannot be disabled from quick controls.')
            return redirect(panel_url)

        target.is_active = not target.is_active
        target.save(update_fields=['is_active', 'updated_at'])
        state = 're-enabled' if target.is_active else 'disabled'
        messages.success(request, f'Account {target.email} has been {state}.')
        next_role = request.POST.get('role', 'all')
        return redirect(f'{panel_url}?role={next_role}')

    def create_manager_view(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied('Only the owner (superuser) can create manager accounts.')

        if request.method == 'POST':
            form = CreateManagerForm(request.POST)
            if form.is_valid():
                try:
                    with transaction.atomic():
                        group = ensure_managers_group()
                        manager = User.objects.create_user(
                            email=form.cleaned_data['email'],
                            password=form.cleaned_data['password1'],
                            full_name=form.cleaned_data['full_name'],
                            default_phone=form.cleaned_data['default_phone'],
                            role='MANAGER',
                            is_staff=True,
                            is_superuser=False,
                            can_adjust_order_price=True,
                            can_collect_cod=True,
                            can_restock_failed_delivery=True,
                            can_view_customers=True,
                            can_manage_catalog=True,
                        )
                        manager.groups.add(group)
                except IntegrityError:
                    form.add_error(
                        'email',
                        'That email address is already registered. Use a separate email for the manager account.',
                    )
                else:
                    messages.success(
                        request,
                        f'Manager account created for {manager.email}. '
                        'They can sign in at /admin/login/ (separate from customer accounts).',
                    )
                    return redirect(reverse('admin:accounts_user_create_manager'))
        else:
            form = CreateManagerForm()

        managers = (
            User.objects.filter(is_staff=True, is_superuser=False)
            .prefetch_related('groups')
            .order_by('-date_joined')
        )
        context = {
            **self.admin_site.each_context(request),
            'title': 'Create manager account',
            'form': form,
            'managers': managers,
            'managers_group_name': MANAGERS_GROUP_NAME,
            'login_path': reverse('admin:login'),
        }
        return render(request, 'admin/accounts/user/create_manager.html', context)


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = ('recipient_name', 'user', 'phone', 'city', 'pincode', 'is_default')
    list_filter = ('is_default', 'state')
    search_fields = ('recipient_name', 'phone', 'pincode', 'city', 'user__email')
    raw_id_fields = ('user',)
