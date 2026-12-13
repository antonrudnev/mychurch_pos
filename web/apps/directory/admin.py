from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.urls import path

from .services.export_data import build_directory_export_zip

from .models import Item, ItemType


@admin.register(ItemType)
class ItemTypeAdmin(admin.ModelAdmin):
    """Настройка отображения типов номенклатуры в админке"""
    list_display = ('id', 'name', 'is_product_group', 'is_open_list', 'order_number')
    prepopulated_fields = {'handle': ('name',)}
    list_display_links = ('name',)
    list_editable = ('order_number',)


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    """Настройка отображения реестра товаров и услуг в админке"""
    list_display = ('id', 'name', 'item_type', 'display_price', 'is_active', 'order_number')
    prepopulated_fields = {'handle': ('name',)}

    # Теперь клик по названию или ID открывает карточку редактирования
    list_display_links = ('name',)
    
    # Поля, которые можно редактировать прямо в списке
    list_editable = ('order_number',)
    
    # Фильтры в правой панели
    list_filter = ('item_type', 'item_type__is_product_group', 'is_active')
    
    # Строка поиска теперь ищет только по названию товара/услуги
    search_fields = ('name__icontains', 'handle__icontains', 'item_type__name__icontains')
    
    # Группировка полей внутри карточки товара/услуги
    fieldsets = (
        ('Основная информация', {
            'fields': ('item_type', 'name', 'handle', 'price')
        }),
        ('Статус', {
            'fields': ('is_active', 'order_number')
        }),
    )

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "export-zip/",
                self.admin_site.admin_view(self.export_zip_view),
                name="directory_item_export_zip",
            ),
        ]
        return custom_urls + urls

    def export_zip_view(self, request):
        if not (
            self.has_view_permission(request)
            and request.user.has_perm("directory.view_itemtype")
        ):
            raise PermissionDenied

        archive_bytes, filename = build_directory_export_zip()
        response = HttpResponse(
            archive_bytes,
            content_type="application/zip",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["has_export_permission"] = (
            self.has_view_permission(request)
            and request.user.has_perm("directory.view_itemtype")
        )
        return super().changelist_view(request, extra_context=extra_context)

    @admin.display(description='Цена / Рекомендуемый взнос', ordering='price')
    def display_price(self, obj):
        if obj.price is None:
            return ""
        return obj.price if obj.price > 0 else "Сумма по запросу"