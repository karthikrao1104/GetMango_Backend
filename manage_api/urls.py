from django.urls import path

from . import views

urlpatterns = [
    path('overview/', views.ManageOverviewView.as_view(), name='manage-overview'),
    path('orders/', views.ManageOrderListView.as_view(), name='manage-orders'),
    path('orders/<str:reference>/', views.ManageOrderDetailView.as_view(), name='manage-order-detail'),
    path('orders/<str:reference>/action/', views.ManageOrderActionView.as_view(), name='manage-order-action'),
    path('customers/', views.ManageCustomersView.as_view(), name='manage-customers'),
    path('catalog/', views.ManageCatalogOverviewView.as_view(), name='manage-catalog'),
    path('catalog/varieties/', views.ManageVarietyCreateView.as_view(), name='manage-variety-create'),
    path('catalog/varieties/<int:pk>/', views.ManageVarietyUpdateView.as_view(), name='manage-variety-update'),
    path('catalog/packs/', views.ManagePackCreateView.as_view(), name='manage-pack-create'),
    path('catalog/packs/<int:pk>/', views.ManagePackUpdateView.as_view(), name='manage-pack-update'),
    path('catalog/pincodes/', views.ManagePincodeListCreateView.as_view(), name='manage-pincodes'),
    path('catalog/pincodes/<int:pk>/', views.ManagePincodeUpdateView.as_view(), name='manage-pincode-detail'),
    path('ordering-status/', views.ManageOrderingStatusView.as_view(), name='manage-ordering-status'),
    path('settings/', views.ManageStoreSettingsView.as_view(), name='manage-settings'),
    path('team/', views.ManageTeamListCreateView.as_view(), name='manage-team'),
    path('team/<int:pk>/', views.ManageTeamUpdateView.as_view(), name='manage-team-detail'),
]
