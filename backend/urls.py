from pathlib import Path

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import FileResponse, Http404, JsonResponse
from django.urls import include, path, re_path

from core import health
from core.admin_dashboard import owner_dashboard_view, toggle_ordering_view

admin.site.site_header = 'Get Mango — Owner Desk'
admin.site.site_title = 'Get Mango Owner'
admin.site.index_title = 'Orders, Harvest & Store Settings'


def serve_spa(request, path_tail=''):
    """Serve the co-hosted storefront or identify the standalone API."""
    dist_dir: Path = settings.FRONTEND_DIST_DIR
    if path_tail:
        candidate = (dist_dir / path_tail).resolve()
        if str(candidate).startswith(str(dist_dir.resolve())) and candidate.is_file():
            return FileResponse(candidate.open('rb'))
    index_file = dist_dir / 'index.html'
    if index_file.is_file():
        return FileResponse(index_file.open('rb'), content_type='text/html; charset=utf-8')
    if not path_tail:
        return JsonResponse({
            'service': 'Get Mango API',
            'status': 'ok',
            'storefront': settings.PUBLIC_SITE_URL or 'https://getmangoo.vercel.app',
            'health': '/api/v1/health/ready/',
        })
    raise Http404('Frontend is hosted separately.')


urlpatterns = [
    path('admin/toggle-ordering/', admin.site.admin_view(toggle_ordering_view), name='gm-admin-toggle-ordering'),
    path('admin/', admin.site.admin_view(owner_dashboard_view), name='gm-admin-dashboard'),
    path('admin/', admin.site.urls),
    path('api/v1/health/live/', health.live, name='health-live'),
    path('api/v1/health/ready/', health.ready, name='health-ready'),
    path('api/v1/', include('accounts.urls')),
    path('api/v1/catalog/', include('catalog.urls')),
    path('api/v1/cart/', include('cart.urls')),
    path('api/v1/', include('orders.urls')),
    path('api/v1/manage/', include('manage_api.urls')),
]

if settings.DEBUG or settings.MEDIA_ROOT.exists():
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Single-origin SPA fallback (excludes /api/, /admin/, /static/, /media/)
urlpatterns += [
    re_path(r'^(?!api/|admin/|static/|media/)(?P<path_tail>.*)$', serve_spa, name='spa-fallback'),
]
