import json

from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import DocumentSyncState, IncomingDocument, OcrIntegrationState
from .services.document_transfer import (
    build_documents_export_payload,
    import_documents_from_payload,
)


@admin.register(DocumentSyncState)
class DocumentSyncStateAdmin(admin.ModelAdmin):
    """Admin configuration for Dropbox synchronization state."""

    list_display = (
        "document_type",
        "folder_path",
        "is_active",
        "last_synced_at",
        "last_error",
    )

    def get_readonly_fields(self, request, obj=None):
        return [
            field.name
            for field in self.model._meta.fields
            if field.name not in ("id", "document_type", "folder_path", "is_active")
        ]


@admin.register(OcrIntegrationState)
class OcrIntegrationStateAdmin(admin.ModelAdmin):
    """Admin configuration for Gemini OCR integration state."""

    list_display = (
        "provider",
        "is_active",
        "last_processed_at",
        "last_error",
    )

    def get_readonly_fields(self, request, obj=None):
        return [
            field.name
            for field in self.model._meta.fields
            if field.name not in ("id", "is_active")
        ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IncomingDocument)
class IncomingDocumentAdmin(admin.ModelAdmin):
    """Admin configuration for downloaded Dropbox documents."""

    actions = ["export_processed_as_json"]
    change_list_template = (
        "admin/integrations/incomingdocument/change_list.html"
    )

    list_display = (
        "original_name",
        "document_type",
        "file_size",
        "status",
        "error_message",
        "created_at",
    )
    list_filter = ("status", "document_type")

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields if field.name != "id"]

    @admin.action(description="Экспортировать обработанные документы в JSON")
    def export_processed_as_json(self, request, queryset):
        payload, exported_count, _ = (
            build_documents_export_payload(queryset)
        )
        if exported_count == 0:
            self.message_user(
                request,
                "Нет обработанных документов для экспорта.",
                level=messages.WARNING,
            )
            return None

        response = HttpResponse(payload, content_type="application/json")
        timestamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
        response["Content-Disposition"] = (
            f'attachment; filename="ocr_docs_{timestamp}.json"'
        )
        return response

    def has_add_permission(self, request):
        return True

    def add_view(self, request, form_url="", extra_context=None):
        if not self.has_add_permission(request):
            raise PermissionDenied

        if request.method == "POST":
            json_file = request.FILES.get("json_file")
            if json_file is None:
                messages.error(request, "Выберите JSON-файл для импорта.")
                return redirect("admin:integrations_incomingdocument_changelist")
            try:
                data = json.load(json_file)
                stats = import_documents_from_payload(data)
            except (UnicodeDecodeError, ValueError) as error:
                messages.error(request, f"Не удалось импортировать JSON: {error}")
                return redirect("admin:integrations_incomingdocument_changelist")

            messages.success(
                request,
                "Импорт завершен. "
                f"Создано документов: {stats['created_count']}; "
                f"обновлено: {stats['updated_count']}; "
                f"пропущено: {stats['skipped_count']}; "
                "импортировано строк: "
                f"{stats['imported_transactions_count']}.",
            )
            if stats["unmatched_item_handles"]:
                messages.warning(
                    request,
                    "Не найдены handle позиций справочника: "
                    + ", ".join(stats["unmatched_item_handles"]),
                )
            return redirect("admin:integrations_incomingdocument_changelist")

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Импорт входящих документов из JSON",
            "has_view_permission": self.has_view_permission(request),
            **(extra_context or {}),
        }
        return TemplateResponse(
            request,
            "admin/integrations/incomingdocument/import_json.html",
            context,
        )

    def has_delete_permission(self, request, obj=None):
        return False
