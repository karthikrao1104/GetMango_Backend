from django.contrib.auth.models import Group, Permission

MANAGERS_GROUP_NAME = 'Managers'

# Base permissions shared by every Manager.
# Optional capabilities (adjust COD price, collect COD, restock failed deliveries,
# view customers, manage catalog) are controlled per-manager on accounts.User flags
# so Super Admin toggles take immediate effect with no hidden group override.
MANAGER_PERMISSION_SPECS = [
    ('orders', 'view_order'),
    ('orders', 'can_view_call_queue'),
    ('orders', 'can_manage_orders'),
    ('orders', 'view_orderitem'),
    ('orders', 'view_orderevent'),
    ('orders', 'view_orderstaffnote'),
    ('catalog', 'view_storesettings'),
    ('catalog', 'view_mangovariety'),
    ('catalog', 'view_pack'),
    ('catalog', 'view_serviceablepincode'),
    ('catalog', 'view_faqitem'),
]


def ensure_managers_group() -> Group:
    """Create or sync the base least-privilege Managers group idempotently."""
    group, _ = Group.objects.get_or_create(name=MANAGERS_GROUP_NAME)
    perms = []
    for app_label, codename in MANAGER_PERMISSION_SPECS:
        perm = Permission.objects.filter(content_type__app_label=app_label, codename=codename).first()
        if perm is not None:
            perms.append(perm)
    group.permissions.set(perms)
    return group
