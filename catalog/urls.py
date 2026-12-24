from django.urls import path

from . import views

urlpatterns = [
    path('settings/', views.StoreSettingsView.as_view(), name='catalog-settings'),
    path('varieties/', views.VarietyListView.as_view(), name='catalog-varieties'),
    path('varieties/<slug:slug>/', views.VarietyDetailView.as_view(), name='catalog-variety-detail'),
    path('packs/', views.PackLookupView.as_view(), name='catalog-packs-lookup'),
    path('pincodes/<str:pincode>/', views.PincodeCheckView.as_view(), name='catalog-pincode-check'),
]
