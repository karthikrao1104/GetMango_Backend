import logging

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.middleware.csrf import get_token, rotate_token
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.ratelimit import enforce_rate_limit

from .models import Address, User
from .serializers import (
    AddressSerializer,
    LoginSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    ProfileUpdateSerializer,
    RegisterSerializer,
    UserSerializer,
)

logger = logging.getLogger(__name__)


@method_decorator(never_cache, name='dispatch')
@method_decorator(ensure_csrf_cookie, name='dispatch')
class CSRFInitView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        token = get_token(request)
        return Response({'csrfToken': token})


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class RegisterView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        enforce_rate_limit(request, scope='auth_register', limit=10, window_seconds=3600)
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        rotate_token(request)
        return Response(
            {'user': UserSerializer(user).data, 'csrfToken': get_token(request)},
            status=status.HTTP_201_CREATED,
        )


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class LoginView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        enforce_rate_limit(request, scope='auth_login', limit=15, window_seconds=900)
        serializer = LoginSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data['user']
        login(request, user)
        rotate_token(request)
        return Response({'user': UserSerializer(user).data, 'csrfToken': get_token(request)})


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class LogoutView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        logout(request)
        rotate_token(request)
        return Response({'detail': 'Signed out.', 'csrfToken': get_token(request)})


@method_decorator(never_cache, name='dispatch')
class MeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({'user': UserSerializer(request.user).data})

    @method_decorator(csrf_protect)
    def patch(self, request):
        serializer = ProfileUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({'user': UserSerializer(request.user).data})


def _build_reset_url(uid: str, token: str) -> str:
    base = (getattr(settings, 'PUBLIC_SITE_URL', '') or '').rstrip('/')
    if not base:
        base = 'http://localhost:5173'
    return f'{base}/reset-password?uid={uid}&token={token}'


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class PasswordResetRequestView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        enforce_rate_limit(request, scope='auth_reset_req', limit=8, window_seconds=3600)
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']

        user = User.objects.filter(email=email, is_active=True).first()
        if user is not None:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            reset_url = _build_reset_url(uid, token)
            subject = 'Reset your Get Mango password'
            body = (
                f'Hello {user.full_name or "there"},\n\n'
                'We received a request to reset the password for your Get Mango account.\n'
                f'Use this single-use link to set a new password:\n\n{reset_url}\n\n'
                'If you did not request this, you can safely ignore this email.\n\n'
                '— Get Mango'
            )
            try:
                send_mail(
                    subject=subject,
                    message=body,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[user.email],
                    fail_silently=False,
                )
            except Exception:
                logger.exception('Failed to dispatch password reset email')

        return Response({
            'detail': 'If an account exists for that email address, we have sent a password reset link.'
        })


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class PasswordResetConfirmView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        enforce_rate_limit(request, scope='auth_reset_confirm', limit=12, window_seconds=3600)
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        uid = serializer.validated_data['uid']
        token = serializer.validated_data['token']
        new_password = serializer.validated_data['new_password']

        try:
            user_id = force_str(urlsafe_base64_decode(uid))
            user = User.objects.get(pk=user_id, is_active=True)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response(
                {'code': 'invalid_token', 'detail': 'This password reset link is invalid or has expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not default_token_generator.check_token(user, token):
            return Response(
                {'code': 'invalid_token', 'detail': 'This password reset link is invalid or has expired.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=['password', 'updated_at'])
        return Response({'detail': 'Your password has been updated. You can now sign in with your new password.'})


@method_decorator(never_cache, name='dispatch')
class AddressListCreateView(generics.ListCreateAPIView):
    serializer_class = AddressSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user)

    @method_decorator(csrf_protect)
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


@method_decorator(never_cache, name='dispatch')
class AddressDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = AddressSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user)

    @method_decorator(csrf_protect)
    def patch(self, request, *args, **kwargs):
        return super().patch(request, *args, **kwargs)

    @method_decorator(csrf_protect)
    def put(self, request, *args, **kwargs):
        return super().put(request, *args, **kwargs)

    @method_decorator(csrf_protect)
    def delete(self, request, *args, **kwargs):
        return super().delete(request, *args, **kwargs)

    def perform_destroy(self, instance):
        with transaction.atomic():
            was_default = instance.is_default
            user = instance.user
            instance.delete()
            if was_default:
                next_addr = Address.objects.filter(user=user).first()
                if next_addr:
                    next_addr.is_default = True
                    next_addr.save(update_fields=['is_default', 'updated_at'])
