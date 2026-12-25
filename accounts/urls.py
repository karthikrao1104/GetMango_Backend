from django.urls import path

from . import views

urlpatterns = [
    path('auth/csrf/', views.CSRFInitView.as_view(), name='auth-csrf'),
    path('auth/register/', views.RegisterView.as_view(), name='auth-register'),
    path('auth/login/', views.LoginView.as_view(), name='auth-login'),
    path('auth/google/', views.GoogleLoginView.as_view(), name='auth-google'),
    path('auth/logout/', views.LogoutView.as_view(), name='auth-logout'),
    path('auth/me/', views.MeView.as_view(), name='auth-me'),
    path('auth/change-password/', views.ChangePasswordView.as_view(), name='auth-change-password'),
    path('auth/password-reset/', views.PasswordResetRequestView.as_view(), name='auth-password-reset'),
    path('auth/password-reset/confirm/', views.PasswordResetConfirmView.as_view(), name='auth-password-reset-confirm'),
    path('account/addresses/', views.AddressListCreateView.as_view(), name='account-addresses'),
    path('account/addresses/<int:pk>/', views.AddressDetailView.as_view(), name='account-address-detail'),
]
