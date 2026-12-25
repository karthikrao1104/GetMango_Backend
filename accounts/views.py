import logging

from django.conf import settings
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.middleware.csrf import get_token, rotate_token
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.ratelimit import enforce_rate_limit
from core.validators import normalize_email_address

from .models import Address, User, UserRole
from .serializers import (
    AddressSerializer,
    ChangePasswordSerializer,
    GoogleLoginSerializer,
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
class GoogleLoginView(APIView):
    """Sign in or register customers using a Google Identity Services ID token."""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        client_id = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        return Response({
            'enabled': bool(client_id),
            'client_id': client_id,
        })

    @method_decorator(csrf_protect)
    def post(self, request):
        enforce_rate_limit(request, scope='auth_google', limit=20, window_seconds=900)
        client_id = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        if not client_id:
            return Response(
                {
                    'code': 'google_not_configured',
                    'detail': 'Google sign-in is not configured yet. Set GOOGLE_OAUTH_CLIENT_ID on the backend.',
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        serializer = GoogleLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        credential = serializer.validated_data['credential']

        try:
            id_info = google_id_token.verify_oauth2_token(
                credential,
                google_requests.Request(),
                client_id,
            )
        except Exception:
            return Response(
                {
                    'code': 'invalid_google_token',
                    'detail': 'Google sign-in could not be verified. Please try again.',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        issuer = id_info.get('iss', '')
        if issuer not in ('accounts.google.com', 'https://accounts.google.com'):
            return Response(
                {
                    'code': 'invalid_google_issuer',
                    'detail': 'Invalid Google sign-in token issuer.',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if id_info.get('email_verified') is not True:
            return Response(
                {
                    'code': 'email_not_verified',
                    'detail': 'Please use a verified Google account email.',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = normalize_email_address(id_info.get('email') or '')
        if not email:
            return Response(
                {
                    'code': 'missing_email',
                    'detail': 'Google did not provide an email address for this account.',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        display_name = (id_info.get('name') or '').strip()[:150] or email.split('@')[0][:150]
        created = False
        user = User.objects.filter(email=email).first()
        if user is None:
            try:
                user = User.objects.create_user(
                    email=email,
                    password=None,
                    full_name=display_name,
                    role=UserRole.CUSTOMER,
                    is_staff=False,
                    is_superuser=False,
                )
                created = True
            except IntegrityError:
                user = User.objects.get(email=email)

        if not user.is_active:
            return Response(
                {
                    'code': 'account_disabled',
                    'detail': 'This account has been disabled. Please contact support.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        if user.is_staff or user.is_superuser:
            return Response(
                {
                    'code': 'staff_password_required',
                    'detail': 'Admin and manager accounts must sign in using email and password.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        rotate_token(request)
        return Response(
            {
                'user': UserSerializer(user).data,
                'csrfToken': get_token(request),
                'created': created,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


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
                if getattr(settings, 'IS_LOCAL_DEV', False) and getattr(settings, 'EMAIL_MODE', '') in ('file', 'console'):
                    logger.info('LOCAL DEV password reset link (EMAIL_MODE=%s): %s', settings.EMAIL_MODE, reset_url)
            except Exception:
                logger.exception('Failed to dispatch password reset email')

        return Response({
            'detail': 'If an account exists for that email address, we have sent a password reset link.'
        })


@method_decorator(never_cache, name='dispatch')
@method_decorator(csrf_protect, name='dispatch')
class ChangePasswordView(APIView):
    """Change password for authenticated users who already have a local password."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        enforce_rate_limit(
            request,
            scope='auth_change_password',
            limit=15,
            window_seconds=3600,
            extra_key=str(request.user.pk),
        )
        if not request.user.has_usable_password():
            return Response(
                {
                    'code': 'password_not_set',
                    'detail': (
                        'Your account uses Google sign-in and does not have a password yet. '
                        'Click "Send password link to email" to set a password via email.'
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ChangePasswordSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data['new_password'])
        request.user.save(update_fields=['password', 'updated_at'])
        # Keep the current session logged in after changing the password
        update_session_auth_hash(request, request.user)
        rotate_token(request)
        return Response({
            'detail': 'Your password has been updated.',
            'user': UserSerializer(request.user).data,
            'csrfToken': get_token(request),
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
