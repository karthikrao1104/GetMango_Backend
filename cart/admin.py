from django.contrib import admin

from .models import Cart, CartItem


class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0
    readonly_fields = ('pack', 'quantity', 'updated_at')


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = ('user', 'item_count', 'updated_at')
    search_fields = ('user__email', 'user__full_name')
    inlines = (CartItemInline,)

    @admin.display(description='Lines')
    def item_count(self, obj):
        return obj.items.count()
