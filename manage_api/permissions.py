from rest_framework import permissions


class IsConsoleStaff(permissions.BasePermission):
    message = 'Manager or admin access is required.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and (user.is_superuser or user.is_staff)
        )


class IsSuperAdminOnly(permissions.BasePermission):
    message = 'Only an Admin (superuser) can perform this action.'

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_active and user.is_superuser)


class CanViewCustomers(permissions.BasePermission):
    message = 'You do not have permission to view customer accounts.'

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.is_active):
            return False
        perms = user.get_effective_permissions()
        return bool(perms.get('can_view_customers'))


class CanManageCatalog(permissions.BasePermission):
    message = 'You do not have permission to manage catalog and stock.'

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.is_active):
            return False
        perms = user.get_effective_permissions()
        return bool(perms.get('can_manage_catalog'))
