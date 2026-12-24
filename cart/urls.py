from django.urls import path

from . import views

urlpatterns = [
    path('', views.CartDetailView.as_view(), name='cart-detail'),
    path('items/', views.CartItemAddView.as_view(), name='cart-item-add'),
    path('items/<int:pack_id>/', views.CartItemDetailView.as_view(), name='cart-item-detail'),
    path('merge/', views.CartMergeView.as_view(), name='cart-merge'),
]
