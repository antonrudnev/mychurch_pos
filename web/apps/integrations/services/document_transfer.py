import json
from datetime import date
from typing import Any

from directory.models import Item
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import QuerySet
from transactions.models import IncomingTransaction

from integrations.models import IncomingDocument


def build_documents_export_payload(
    queryset: QuerySet[IncomingDocument],
) -> tuple[str, int, int]:
    """Serialize processed documents and all of their incoming transaction rows."""
    processed_documents = queryset.filter(
        status=IncomingDocument.Status.PROCESSED
    )
    payload: list[dict[str, Any]] = []

    document_fields = (
        "dropbox_file_id",
        "document_type",
        "content_hash",
        "original_name",
        "dropbox_path",
        "file_size",
        "status",
        "error_message",
    )
    transaction_fields = (
        "row_number",
        "report_date",
        "raw_name",
        "price",
        "quantity",
        "raw_counts",
        "is_deleted",
    )

    for document in processed_documents:
        document_data = {
            field: getattr(document, field) for field in document_fields
        }
        document_data["transactions"] = []

        incoming_rows = IncomingTransaction.objects.all_with_deleted().filter(
            document=document
        ).select_related("item")
        for incoming_row in incoming_rows:
            row_data = {
                field: getattr(incoming_row, field)
                for field in transaction_fields
            }
            row_data["item_handle"] = (
                incoming_row.item.handle if incoming_row.item else None
            )
            document_data["transactions"].append(row_data)

        payload.append(document_data)

    exported_count = len(payload)
    skipped_count = queryset.exclude(
        status=IncomingDocument.Status.PROCESSED
    ).count()
    return (
        json.dumps(payload, cls=DjangoJSONEncoder, ensure_ascii=False, indent=2),
        exported_count,
        skipped_count,
    )


def _read_report_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError("report_date должен быть датой в формате YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(
            "report_date должен быть датой в формате YYYY-MM-DD."
        ) from error


@transaction.atomic
def import_documents_from_payload(data: list) -> dict[str, Any]:
    """Import processed OCR results without transferring local scan files."""
    if not isinstance(data, list):
        raise ValueError("JSON-файл должен содержать список документов.")

    items_by_handle = {
        item.handle: item
        for item in Item.objects.exclude(handle="").iterator()
    }
    stats: dict[str, Any] = {
        "created_count": 0,
        "updated_count": 0,
        "skipped_count": 0,
        "imported_transactions_count": 0,
        "unmatched_item_handles": set(),
    }
    required_document_fields = (
        "dropbox_file_id",
        "document_type",
        "original_name",
        "dropbox_path",
    )
    required_transaction_fields = ("row_number", "price", "quantity")

    for record in data:
        if not isinstance(record, dict):
            raise ValueError("Каждый документ в JSON должен быть объектом.")
        missing_fields = [
            field for field in required_document_fields if field not in record
        ]
        if missing_fields:
            raise ValueError(
                "В документе отсутствуют обязательные поля: "
                + ", ".join(missing_fields)
            )

        transactions = record.get("transactions", [])
        if not isinstance(transactions, list):
            raise ValueError("Поле transactions должно быть списком.")
        for incoming_row in transactions:
            if not isinstance(incoming_row, dict):
                raise ValueError("Каждая запись transactions должна быть объектом.")
            missing_fields = [
                field
                for field in required_transaction_fields
                if field not in incoming_row
            ]
            if missing_fields:
                raise ValueError(
                    "В записи transactions отсутствуют обязательные поля: "
                    + ", ".join(missing_fields)
                )

        document = IncomingDocument.objects.filter(
            dropbox_file_id=record["dropbox_file_id"]
        ).first()
        if document is None:
            document = IncomingDocument.objects.filter(
                original_name=record["original_name"]
            ).first()

        if document and document.status in (
            IncomingDocument.Status.PROCESSED,
            IncomingDocument.Status.DELETED,
        ):
            stats["skipped_count"] += 1
            continue

        if document:
            document.document_type = record["document_type"]
            document.status = IncomingDocument.Status.PROCESSED
            document.error_message = ""
            document.save(
                update_fields=["document_type", "status", "error_message"]
            )
            IncomingTransaction.objects.all_with_deleted().filter(
                document=document,
                transaction__isnull=True,
            ).delete()
            stats["updated_count"] += 1
        else:
            document = IncomingDocument.objects.create(
                dropbox_file_id=record["dropbox_file_id"],
                document_type=record["document_type"],
                content_hash=record.get("content_hash", ""),
                original_name=record["original_name"],
                dropbox_path=record["dropbox_path"],
                local_file="",
                file_size=record.get("file_size", 0),
                status=IncomingDocument.Status.PROCESSED,
                error_message=record.get("error_message", ""),
            )
            stats["created_count"] += 1

        for incoming_row in transactions:
            item_handle = incoming_row.get("item_handle")
            item = items_by_handle.get(item_handle) if item_handle else None
            if item_handle and item is None:
                stats["unmatched_item_handles"].add(item_handle)

            IncomingTransaction.objects.create(
                document=document,
                row_number=incoming_row["row_number"],
                report_date=_read_report_date(
                    incoming_row.get("report_date")
                ),
                item=item,
                raw_name=incoming_row.get("raw_name", ""),
                price=incoming_row["price"],
                quantity=incoming_row["quantity"],
                raw_counts=incoming_row.get("raw_counts") or [],
                is_deleted=incoming_row.get("is_deleted", False),
                transaction=None,
                processed_by=None,
            )
            stats["imported_transactions_count"] += 1

    stats["unmatched_item_handles"] = sorted(
        stats["unmatched_item_handles"]
    )
    return stats
