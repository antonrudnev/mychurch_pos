import json
from contextvars import ContextVar
from datetime import timedelta

from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import (
    ClusterNode,
    ClusterState,
    DocumentSyncState,
    DnsSwitchLog,
    IncomingDocument,
    OcrIntegrationState,
)
from .services.document_transfer import (
    build_documents_export_payload,
    import_documents_from_payload,
)


_availability_context = ContextVar("cluster_node_availability_context", default=None)


@admin.register(ClusterNode)
class ClusterNodeAdmin(admin.ModelAdmin):
    list_display = (
        "node_host",
        "role",
        "weight",
        "is_active",
        "force_override",
        "availability_status",
        "last_seen",
    )
    list_editable = ("weight", "is_active", "force_override")
    readonly_fields = ("node_host", "visible_external", "last_seen")

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        cache = getattr(request, "_live_internal_nodes", None)
        threshold_cache = getattr(request, "_availability_threshold", None)
        if cache is None:
            threshold = timezone.now() - timedelta(seconds=180)
            cache = list(
                self.model.objects
                .filter(
                    role=ClusterNode.Role.INTERNAL,
                    is_active=True,
                    last_seen__gte=threshold,
                )
                .only("node_host", "visible_external")
            )
            request._live_internal_nodes = cache
            request._availability_threshold = threshold
        else:
            threshold = threshold_cache

        _availability_context.set({
            "live_internal_nodes": request._live_internal_nodes,
            "threshold": threshold,
        })

        return queryset

    @admin.display(description="Статус доступности")
    def availability_status(self, obj):
        context = _availability_context.get()
        if context is None:
            return "Не проверяется"

        threshold = context["threshold"]
        live_internal_nodes = context["live_internal_nodes"]

        is_node_live = (
            obj.is_active
            and obj.last_seen is not None
            and obj.last_seen >= threshold
        )
        if not is_node_live:
            return "Выключен / нет отклика"

        if obj.role == ClusterNode.Role.INTERNAL:
            return f"Активен, видит {len(obj.visible_external or [])} внеш. узлов"

        live_internal_count = len(live_internal_nodes)
        if live_internal_count == 0:
            return "Не проверяется (внутренние узлы выключены)"

        visible_count = sum(
            1
            for internal_node in live_internal_nodes
            if obj.node_host in (internal_node.visible_external or [])
        )
        if visible_count == live_internal_count:
            return (
                f"Доступен (виден всем внутренним: "
                f"{visible_count}/{live_internal_count})"
            )
        if visible_count > 0:
            return (
                f"Частично заблокирован "
                f"(виден {visible_count}/{live_internal_count})"
            )
        return f"Заблокирован для внутренних (0/{live_internal_count})"

    def has_add_permission(self, request):
        return False


@admin.register(ClusterState)
class ClusterStateAdmin(admin.ModelAdmin):
    list_display = (
        "updated_at",
        "last_valid_external",
    )
    readonly_fields = ("id", "last_valid_external", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
    
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DnsSwitchLog)
class DnsSwitchLogAdmin(admin.ModelAdmin):
    readonly_fields = (
        "created_at",
        "initiator_host",
        "target_host",
        "resolved_ip",
        "reason",
    )
    list_filter = ("reason", "initiator_host", "target_host", "created_at")
    list_display = (
        "created_at",
        "initiator_host",
        "target_host",
        "resolved_ip",
        "reason",
    )
    ordering = ("-created_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
            return False

    def has_delete_permission(self, request, obj=None):
        return False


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
    list_filter = ("status", "document_type", "created_at")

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

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
