from django.contrib.auth import authenticate, password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import serializers

from core.validators import normalize_email_address, normalize_indian_mobile, normalize_pincode

from .models import Address, User


class UserSerializer(serializers.ModelSerializer):
    permissions = serializers.SerializerMethodField()
    has_usable_password = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id',
            'email',
            'full_name',
            'default_phone',
            'role',
            'date_joined',
            'is_staff',
            'is_superuser',
            'has_usable_password',
            'permissions',
        ]
        read_only_fields = fields

    def get_permissions(self, obj):
        return obj.get_effective_permissions()

    def get_has_usable_password(self, obj):
        return bool(obj.has_usable_password())


class ProfileUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['full_name', 'default_phone']

    def validate_full_name(self, value):
        cleaned = (value or '').strip()
        if len(cleaned) < 2:
            raise serializers.ValidationError('Please enter your full name.')
        return cleaned

    def validate_default_phone(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            return ''
        try:
            return normalize_indian_mobile(cleaned)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0])


class RegisterSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)
    password_confirm = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)

    def validate_full_name(self, value):
        cleaned = (value or '').strip()
        if len(cleaned) < 2:
            raise serializers.ValidationError('Please enter your full name.')
        return cleaned

    def validate_email(self, value):
        normalized = normalize_email_address(value)
        if not normalized:
            raise serializers.ValidationError('Please enter a valid email address.')
        return normalized

    def validate(self, attrs):
        if attrs['password'] != attrs['password_confirm']:
            raise serializers.ValidationError({'password_confirm': 'Passwords do not match.'})

        email = attrs['email']
        temp_user = User(email=email, full_name=attrs['full_name'])
        try:
            password_validation.validate_password(attrs['password'], user=temp_user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'password': list(exc.messages)})

        # Neutral guidance without revealing account state or modifying existing accounts.
        if User.objects.filter(email=email).exists():
            raise serializers.ValidationError({
                'email': (
                    "We couldn't create an account with this email address. "
                    'If you already have an account, please sign in or reset your password.'
                )
            })
        return attrs

    def create(self, validated_data):
        try:
            with transaction.atomic():
                return User.objects.create_user(
                    email=validated_data['email'],
                    password=validated_data['password'],
                    full_name=validated_data['full_name'],
                )
        except IntegrityError as exc:
            raise serializers.ValidationError({
                'email': (
                    "We couldn't create an account with this email address. "
                    'If you already have an account, please sign in or reset your password.'
                )
            }) from exc


class LoginSerializer(serializers.Serializer):
    email = serializers.CharField(max_length=254)
    password = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)

    def validate(self, attrs):
        email = normalize_email_address(attrs.get('email', ''))
        password = attrs.get('password', '')
        request = self.context.get('request')
        user = authenticate(request=request, username=email, password=password)
        if user is None or not user.is_active:
            raise serializers.ValidationError(
                {'non_field_errors': ['Incorrect email or password. Please try again.']}
            )
        attrs['user'] = user
        return attrs


class GoogleLoginSerializer(serializers.Serializer):
    credential = serializers.CharField(write_only=True, trim_whitespace=True)


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)

    def validate_email(self, value):
        return normalize_email_address(value)


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)

    def validate(self, attrs):
        user = self.context['request'].user
        if not user.check_password(attrs['old_password']):
            raise serializers.ValidationError({'old_password': ['Current password is incorrect.']})
        if attrs['new_password'] != attrs['new_password_confirm']:
            raise serializers.ValidationError({'new_password_confirm': ['New passwords do not match.']})
        try:
            password_validation.validate_password(attrs['new_password'], user=user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'new_password': list(exc.messages)})
        return attrs


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, style={'input_type': 'password'}, trim_whitespace=False)

    def validate(self, attrs):
        if attrs['new_password'] != attrs['new_password_confirm']:
            raise serializers.ValidationError({'new_password_confirm': 'Passwords do not match.'})
        try:
            password_validation.validate_password(attrs['new_password'])
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'new_password': list(exc.messages)})
        return attrs


class AddressSerializer(serializers.ModelSerializer):
    class Meta:
        model = Address
        fields = [
            'id',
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
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate_recipient_name(self, value):
        return (value or '').strip()

    def validate_phone(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            return ''
        try:
            return normalize_indian_mobile(cleaned)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0])

    def validate_pincode(self, value):
        cleaned = (value or '').strip()
        if not cleaned:
            return ''
        try:
            return normalize_pincode(cleaned)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0])

    def validate_address_line1(self, value):
        return (value or '').strip()

    def validate_locality(self, value):
        return (value or '').strip()

    def validate_city(self, value):
        return (value or '').strip()

    def validate_state(self, value):
        return (value or '').strip()

    def _save_with_default(self, user, instance, validated_data):
        make_default = validated_data.get('is_default', False)
        with transaction.atomic():
            if make_default:
                Address.objects.filter(user=user, is_default=True).update(is_default=False)
            elif not Address.objects.filter(user=user).exclude(pk=getattr(instance, 'pk', None)).exists():
                validated_data['is_default'] = True
            if instance is None:
                return Address.objects.create(user=user, **validated_data)
            for key, val in validated_data.items():
                setattr(instance, key, val)
            instance.save()
            return instance

    def create(self, validated_data):
        return self._save_with_default(self.context['request'].user, None, validated_data)

    def update(self, instance, validated_data):
        return self._save_with_default(self.context['request'].user, instance, validated_data)
