from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from core.validators import normalize_email_address, normalize_indian_mobile, normalize_pincode, validate_indian_mobile, validate_pincode


class UserRole(models.TextChoices):
    CUSTOMER = 'CUSTOMER', 'Customer'
    MANAGER = 'MANAGER', 'Manager'
    ADMIN = 'ADMIN', 'Admin (Superuser)'


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError('An email address is required.')
        normalized = normalize_email_address(email)
        if not normalized:
            raise ValueError('An email address is required.')
        user = self.model(email=normalized, **extra_fields)
        user.set_password(password)
        user.full_clean()
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', False)
        extra_fields.setdefault('is_superuser', False)
        if extra_fields.get('is_superuser'):
            extra_fields['role'] = UserRole.ADMIN
            extra_fields['is_staff'] = True
        elif extra_fields.get('is_staff'):
            extra_fields.setdefault('role', UserRole.MANAGER)
        else:
            extra_fields.setdefault('role', UserRole.CUSTOMER)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields['role'] = UserRole.ADMIN
        extra_fields.setdefault('can_adjust_order_price', True)
        extra_fields.setdefault('can_collect_cod', True)
        extra_fields.setdefault('can_restock_failed_delivery', True)
        extra_fields.setdefault('can_view_customers', True)
        extra_fields.setdefault('can_manage_catalog', True)
        if extra_fields.get('is_staff') is not True:
            raise ValueError('Superuser must have is_staff=True.')
        if extra_fields.get('is_superuser') is not True:
            raise ValueError('Superuser must have is_superuser=True.')
        if not password:
            raise ValueError('Superuser must have a password.')
        return self._create_user(email, password, **extra_fields)

    def get_by_natural_key(self, username):
        return self.get(email=normalize_email_address(username))


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField('email address', max_length=254, unique=True)
    full_name = models.CharField('full name', max_length=150)
    default_phone = models.CharField(
        'mobile number',
        max_length=20,
        blank=True,
        validators=[],
        help_text='Optional default Indian mobile number (not required to be unique across family accounts).',
    )
    role = models.CharField(
        'account role',
        max_length=16,
        choices=UserRole.choices,
        default=UserRole.CUSTOMER,
        db_index=True,
    )
    # Explicit manager capabilities controlled only by an Admin (Superuser)
    can_adjust_order_price = models.BooleanField(default=False)
    can_collect_cod = models.BooleanField(default=False)
    can_restock_failed_delivery = models.BooleanField(default=False)
    can_view_customers = models.BooleanField(default=False)
    can_manage_catalog = models.BooleanField(default=False)

    is_staff = models.BooleanField('staff status', default=False)
    is_active = models.BooleanField('active', default=True)
    date_joined = models.DateTimeField('date joined', default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = 'email'
    EMAIL_FIELD = 'email'
    REQUIRED_FIELDS = ['full_name']

    class Meta:
        verbose_name = 'user'
        verbose_name_plural = 'users'
        constraints = [
            models.UniqueConstraint(
                Lower('email'),
                name='accounts_user_email_ci_unique',
            ),
        ]

    def __str__(self):
        return self.email

    @property
    def is_admin_role(self) -> bool:
        return bool(self.is_superuser or self.role == UserRole.ADMIN)

    @property
    def is_manager_role(self) -> bool:
        return bool((self.is_staff and not self.is_superuser) or self.role == UserRole.MANAGER)

    def get_effective_permissions(self) -> dict:
        if self.is_superuser:
            return {
                'can_access_console': True,
                'can_view_orders': True,
                'can_manage_orders': True,
                'can_adjust_order_price': True,
                'can_collect_cod': True,
                'can_restock_failed_delivery': True,
                'can_view_customers': True,
                'can_manage_catalog': True,
                'can_manage_store_settings': True,
                'can_toggle_ordering': True,
                'can_manage_team': True,
            }
        if self.is_staff or self.role == UserRole.MANAGER:
            return {
                'can_access_console': True,
                'can_view_orders': True,
                'can_manage_orders': True,
                'can_adjust_order_price': bool(self.can_adjust_order_price),
                'can_collect_cod': bool(self.can_collect_cod),
                'can_restock_failed_delivery': bool(self.can_restock_failed_delivery),
                'can_view_customers': bool(self.can_view_customers),
                'can_manage_catalog': bool(self.can_manage_catalog),
                'can_manage_store_settings': False,
                'can_toggle_ordering': True,
                'can_manage_team': False,
            }
        return {
            'can_access_console': False,
            'can_view_orders': False,
            'can_manage_orders': False,
            'can_adjust_order_price': False,
            'can_collect_cod': False,
            'can_restock_failed_delivery': False,
            'can_view_customers': False,
            'can_manage_catalog': False,
            'can_manage_store_settings': False,
            'can_toggle_ordering': False,
            'can_manage_team': False,
        }

    def sync_role_flags(self):
        if self.is_superuser:
            self.role = UserRole.ADMIN
            self.is_staff = True
            self.can_adjust_order_price = True
            self.can_collect_cod = True
            self.can_restock_failed_delivery = True
            self.can_view_customers = True
            self.can_manage_catalog = True
        elif self.role == UserRole.MANAGER or self.is_staff:
            self.role = UserRole.MANAGER
            self.is_staff = True
        else:
            self.role = UserRole.CUSTOMER
            self.is_staff = False
            self.can_adjust_order_price = False
            self.can_collect_cod = False
            self.can_restock_failed_delivery = False
            self.can_view_customers = False
            self.can_manage_catalog = False

    def clean(self):
        super().clean()
        self.email = normalize_email_address(self.email)
        self.full_name = (self.full_name or '').strip()
        if self.default_phone:
            self.default_phone = normalize_indian_mobile(self.default_phone)
        self.sync_role_flags()

    def save(self, *args, **kwargs):
        self.email = normalize_email_address(self.email)
        if self.default_phone:
            self.default_phone = normalize_indian_mobile(self.default_phone)
        self.sync_role_flags()
        super().save(*args, **kwargs)


class Address(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='addresses',
    )
    label = models.CharField(max_length=60, blank=True, help_text='Optional nickname such as Home or Parents.')
    recipient_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=20, blank=True, validators=[validate_indian_mobile])
    address_line1 = models.CharField('house / flat / street', max_length=255, blank=True)
    locality = models.CharField('village / locality', max_length=150, blank=True)
    landmark = models.CharField(max_length=150, blank=True)
    city = models.CharField('city / district', max_length=120, blank=True)
    state = models.CharField(max_length=120, blank=True)
    pincode = models.CharField('PIN code', max_length=6, blank=True, validators=[validate_pincode])
    delivery_note = models.CharField(max_length=300, blank=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'saved address'
        verbose_name_plural = 'saved addresses'
        ordering = ['-is_default', '-updated_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['user'],
                condition=Q(is_default=True),
                name='accounts_one_default_address_per_user',
            ),
        ]
        indexes = [
            models.Index(fields=['user', 'is_default']),
        ]

    def __str__(self):
        prefix = f'{self.label}: ' if self.label else ''
        return f'{prefix}{self.recipient_name}, {self.city} - {self.pincode}'

    def clean(self):
        super().clean()
        self.recipient_name = (self.recipient_name or '').strip()
        self.address_line1 = (self.address_line1 or '').strip()
        self.locality = (self.locality or '').strip()
        self.landmark = (self.landmark or '').strip()
        self.city = (self.city or '').strip()
        self.state = (self.state or '').strip()
        self.delivery_note = (self.delivery_note or '').strip()
        self.phone = normalize_indian_mobile(self.phone) if self.phone else ''
        self.pincode = normalize_pincode(self.pincode) if self.pincode else ''

    def save(self, *args, **kwargs):
        if self.phone:
            self.phone = normalize_indian_mobile(self.phone)
        if self.pincode:
            self.pincode = normalize_pincode(self.pincode)
        super().save(*args, **kwargs)
