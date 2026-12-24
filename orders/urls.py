from django.urls import path

from . import views

urlpatterns = [
    path('checkout/quote/', views.CheckoutQuoteView.as_view(), name='checkout-quote'),
    path('checkout/orders/', views.CheckoutPlaceOrderView.as_view(), name='checkout-place-order'),
    path(
        'checkout/attempt/<str:idempotency_key>/',
        views.CheckoutAttemptRecoveryView.as_view(),
        name='checkout-attempt-recovery',
    ),
    path('orders/', views.OrderListView.as_view(), name='orders-list'),
    path('orders/<str:reference>/', views.OrderDetailView.as_view(), name='orders-detail'),
    path('orders/<str:reference>/cancel/', views.OrderCancelView.as_view(), name='orders-cancel'),
]
