import csv
import io
import zipfile
from datetime import datetime
from pathlib import Path

from django.db import DEFAULT_DB_ALIAS

from ..models import Item, ItemType


ITEMTYPE_COLUMNS = (
    "name",
    "handle",
    "is_product_group",
    "is_open_list",
    "order_number",
)

ITEM_COLUMNS = (
    "fk__directory_itemtype__handle",
    "name",
    "handle",
    "price",
    "is_active",
    "order_number",
)


def _csv_bytes(columns: tuple[str, ...], rows) -> bytes:
    buffer = io.BytesIO()
    text = io.TextIOWrapper(
        buffer,
        encoding="utf-8-sig",
        newline="",
        write_through=True,
    )
    writer = csv.writer(text, delimiter=",", lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    text.flush()
    text.detach()
    return buffer.getvalue()


def build_directory_export_zip(
    database: str = DEFAULT_DB_ALIAS,
) -> tuple[bytes, str]:
    item_types = ItemType._base_manager.using(database).order_by(
        "is_product_group",
        "order_number",
        "name",
        "pk",
    )
    itemtype_rows = [
        (
            item_type.name,
            item_type.handle,
            "1" if item_type.is_product_group else "0",
            "1" if item_type.is_open_list else "0",
            item_type.order_number,
        )
        for item_type in item_types
    ]

    items = (
        Item._base_manager.using(database)
        .select_related("item_type")
        .order_by(
            "item_type__is_product_group",
            "item_type__order_number",
            "item_type__name",
            "item_type__pk",
            "name",
            "order_number",
            "pk",
        )
    )
    item_rows = [
        (
            item.item_type.handle,
            item.name,
            item.handle,
            "" if item.price is None else str(item.price),
            "1" if item.is_active else "0",
            item.order_number,
        )
        for item in items
    ]

    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(
        archive_buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        archive.writestr(
            "01_directory_itemtype.csv",
            _csv_bytes(ITEMTYPE_COLUMNS, itemtype_rows),
        )
        archive.writestr(
            "02_directory_item.csv",
            _csv_bytes(ITEM_COLUMNS, item_rows),
        )

    filename = f"directory_export_{datetime.now().strftime('%Y-%m-%d_%H-%M')}.zip"
    return archive_buffer.getvalue(), filename
