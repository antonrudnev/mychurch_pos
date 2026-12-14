import json
import os
import re
import tempfile
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from directory.models import Item, ItemType
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import FileResponse
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory
from django.utils import timezone

from .admin import ClusterNodeAdmin
from .models import ClusterNode, DocumentType, IncomingDocument
from .services.document_transfer import (
    build_documents_export_payload,
    import_documents_from_payload,
)
from transactions.models import IncomingTransaction, Transaction


class IncomingDocumentFileViewTests(TestCase):
    def setUp(self):
        self.media_root = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_root.cleanup)
        settings_override = override_settings(MEDIA_ROOT=self.media_root.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

        self.user = get_user_model().objects.create_user(
            username='document-viewer',
            password='test-password',
        )
        self.client.force_login(self.user)
        self.document = IncomingDocument.objects.create(
            document_type=DocumentType.PRODUCT_REPORT,
            dropbox_file_id='incoming-document-file-test',
            original_name='Исходная ведомость.pdf',
            dropbox_path='/reports/Исходная ведомость.pdf',
            local_file=SimpleUploadedFile(
                'Исходная ведомость.pdf',
                b'%PDF-1.4\nsample document\n',
                content_type='application/pdf',
            ),
        )

    def grant_permission(self, codename):
        permission = Permission.objects.get(
            content_type__app_label='integrations',
            codename=codename,
        )
        self.user.user_permissions.add(permission)

    def grant_incoming_page_permission(self):
        permission = Permission.objects.get(
            content_type__app_label='transactions',
            codename='view_incomingtransaction',
        )
        self.user.user_permissions.add(permission)

    def file_url(self):
        return reverse(
            'integrations:incoming_document_file',
            args=[self.document.pk],
        )

    def incoming_page_url(self):
        return reverse(
            'transactions:incoming_document',
            args=[self.document.pk],
        )

    def test_file_requires_permission_and_page_hides_the_file_link(self):
        self.grant_incoming_page_permission()

        page = self.client.get(self.incoming_page_url())
        response = self.client.get(self.file_url())
        self.addCleanup(response.close)

        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, f'href="{self.file_url()}"')
        self.assertEqual(response.status_code, 403)

    def test_authorized_file_is_served_inline_with_utf8_filename(self):
        self.grant_permission('view_incomingdocument')
        self.grant_incoming_page_permission()

        page = self.client.get(self.incoming_page_url())
        response = self.client.get(self.file_url())
        self.addCleanup(response.close)

        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        link_match = re.search(
            rf'<a\b[^>]*href="{re.escape(self.file_url())}"[^>]*>',
            html,
        )
        self.assertIsNotNone(link_match)
        self.assertIn('target="_blank"', link_match.group())
        self.assertIn('rel="noopener"', link_match.group())
        self.assertNotRegex(link_match.group(), r'\sdownload(?:\s|=|>)')
        self.assertIsInstance(response, FileResponse)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response['Content-Disposition'].startswith('inline;'))
        self.assertEqual(
            response['Content-Disposition'],
            content_disposition_header(
                False,
                self.document.local_file.name.rsplit('/', 1)[-1],
            ),
        )
        self.assertEqual(
            b''.join(response.streaming_content),
            b'%PDF-1.4\nsample document\n',
        )

    def test_missing_or_unattached_file_returns_404(self):
        self.grant_permission('view_incomingdocument')
        for file_name in ('', 'dropbox/missing.pdf'):
            with self.subTest(file_name=file_name):
                self.document.local_file = file_name
                self.document.save(update_fields=['local_file'])
                response = self.client.get(self.file_url())
                self.assertEqual(response.status_code, 404, response.get('Location'))


class DocumentTransferTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="document-transfer-user",
            password="test-password",
        )
        self.item_type = ItemType.objects.create(
            name="Категория переноса",
            handle="transfer-category",
        )
        self.item = Item.objects.create(
            item_type=self.item_type,
            name="Позиция для переноса",
            handle="transfer-item",
            price=Decimal("12.50"),
        )

    def create_document(self, *, status=IncomingDocument.Status.DOWNLOADED, **kwargs):
        values = {
            "document_type": DocumentType.PRODUCT_REPORT,
            "dropbox_file_id": "transfer-file",
            "original_name": "Ведомость.xlsx",
            "dropbox_path": "/reports/Ведомость.xlsx",
            "status": status,
        }
        values.update(kwargs)
        return IncomingDocument.objects.create(**values)

    def test_export_includes_only_processed_documents_and_deleted_rows(self):
        processed = self.create_document(
            status=IncomingDocument.Status.PROCESSED
        )
        unprocessed = self.create_document(
            dropbox_file_id="unprocessed-file",
            original_name="Необработанная.xlsx",
        )
        transaction = Transaction.objects.create(
            item=self.item,
            price=Decimal("12.50"),
            quantity=1,
            cashier=self.user,
        )
        IncomingTransaction.objects.create(
            document=processed,
            row_number=3,
            item=self.item,
            price=Decimal("12.50"),
            quantity=1,
            raw_name="Распознанное имя",
            raw_counts=[1],
            transaction=transaction,
            processed_by=self.user,
            is_deleted=True,
        )

        payload, exported_count, skipped_count = (
            build_documents_export_payload(
                IncomingDocument.objects.filter(
                    pk__in=[processed.pk, unprocessed.pk]
                )
            )
        )
        documents = json.loads(payload)

        self.assertEqual((exported_count, skipped_count), (1, 1))
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["dropbox_file_id"], processed.dropbox_file_id)
        self.assertNotIn("local_file", documents[0])
        self.assertEqual(len(documents[0]["transactions"]), 1)
        exported_row = documents[0]["transactions"][0]
        self.assertEqual(exported_row["item_handle"], self.item.handle)
        self.assertTrue(exported_row["is_deleted"])
        self.assertNotIn("transaction", exported_row)
        self.assertNotIn("processed_by", exported_row)

    def test_import_updates_pending_document_without_changing_local_file(self):
        document = self.create_document(
            status=IncomingDocument.Status.ERROR,
            error_message="OCR error",
            local_file="dropbox/original.pdf",
        )
        old_row = IncomingTransaction.objects.create(
            document=document,
            row_number=1,
            item=self.item,
            price=Decimal("1.00"),
            quantity=1,
        )
        payload = [
            {
                "dropbox_file_id": "different-dropbox-id",
                "document_type": DocumentType.CANDLE_REPORT,
                "content_hash": "hash",
                "original_name": document.original_name,
                "dropbox_path": document.dropbox_path,
                "file_size": 10,
                "status": IncomingDocument.Status.PROCESSED,
                "error_message": "",
                "transactions": [
                    {
                        "row_number": 2,
                        "report_date": "2025-03-04",
                        "item_handle": self.item.handle,
                        "raw_name": "Имя не совпадает с названием позиции",
                        "price": "12.50",
                        "quantity": 2,
                        "raw_counts": [2],
                        "is_deleted": False,
                    }
                ],
            }
        ]

        stats = import_documents_from_payload(payload)

        document.refresh_from_db()
        imported_row = IncomingTransaction.objects.get(
            document=document,
            row_number=2,
        )
        self.assertEqual(document.document_type, DocumentType.CANDLE_REPORT)
        self.assertEqual(document.dropbox_file_id, "transfer-file")
        self.assertEqual(document.status, IncomingDocument.Status.PROCESSED)
        self.assertEqual(document.error_message, "")
        self.assertEqual(document.local_file.name, "dropbox/original.pdf")
        self.assertFalse(
            IncomingTransaction.objects.all_with_deleted()
            .filter(pk=old_row.pk)
            .exists()
        )
        self.assertEqual(imported_row.item, self.item)
        self.assertEqual(imported_row.report_date.isoformat(), "2025-03-04")
        self.assertIsNone(imported_row.transaction)
        self.assertIsNone(imported_row.processed_by)
        self.assertEqual(stats["updated_count"], 1)
        self.assertEqual(stats["imported_transactions_count"], 1)

    def test_import_creates_document_without_local_file_and_matches_handle_only(self):
        payload = [
            {
                "dropbox_file_id": "new-transfer-file",
                "document_type": DocumentType.PRODUCT_REPORT,
                "content_hash": "",
                "original_name": "Новая ведомость.xlsx",
                "dropbox_path": "/reports/new.xlsx",
                "file_size": 20,
                "transactions": [
                    {
                        "row_number": 1,
                        "report_date": None,
                        "item_handle": "missing-item-handle",
                        "raw_name": self.item.name,
                        "price": "3.00",
                        "quantity": 1,
                        "raw_counts": [],
                        "is_deleted": False,
                    }
                ],
            }
        ]

        stats = import_documents_from_payload(payload)

        document = IncomingDocument.objects.get(
            dropbox_file_id="new-transfer-file"
        )
        imported_row = IncomingTransaction.objects.get(document=document)
        self.assertEqual(document.status, IncomingDocument.Status.PROCESSED)
        self.assertFalse(document.local_file)
        self.assertIsNone(imported_row.item)
        self.assertEqual(
            stats["unmatched_item_handles"],
            ["missing-item-handle"],
        )

    def test_import_skips_processed_and_deleted_documents(self):
        processed = self.create_document(
            status=IncomingDocument.Status.PROCESSED,
            error_message="keep processed state",
        )
        deleted = self.create_document(
            status=IncomingDocument.Status.DELETED,
            dropbox_file_id="deleted-transfer-file",
            original_name="Удаленная.xlsx",
            error_message="keep deleted state",
        )
        payload = [
            {
                "dropbox_file_id": processed.dropbox_file_id,
                "document_type": DocumentType.CANDLE_REPORT,
                "original_name": processed.original_name,
                "dropbox_path": processed.dropbox_path,
                "transactions": [],
            },
            {
                "dropbox_file_id": deleted.dropbox_file_id,
                "document_type": DocumentType.CANDLE_REPORT,
                "original_name": deleted.original_name,
                "dropbox_path": deleted.dropbox_path,
                "transactions": [],
            },
        ]

        stats = import_documents_from_payload(payload)

        processed.refresh_from_db()
        deleted.refresh_from_db()
        self.assertEqual(processed.document_type, DocumentType.PRODUCT_REPORT)
        self.assertEqual(processed.error_message, "keep processed state")
        self.assertEqual(deleted.status, IncomingDocument.Status.DELETED)
        self.assertEqual(deleted.error_message, "keep deleted state")
        self.assertEqual(stats["skipped_count"], 2)


class IncomingDocumentAdminTransferTests(TestCase):
    def setUp(self):
        self.admin_user = get_user_model().objects.create_superuser(
            username="document-transfer-admin",
            password="test-password",
            email="admin@example.com",
        )
        self.client.force_login(self.admin_user)
        self.add_url = reverse("admin:integrations_incomingdocument_add")
        self.changelist_url = reverse(
            "admin:integrations_incomingdocument_changelist"
        )

    def test_add_view_renders_json_import_form(self):
        response = self.client.get(self.add_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, 'name="json_file"')
        self.assertContains(response, "Импортировать")

    def test_add_view_imports_uploaded_json_and_redirects(self):
        payload = [
            {
                "dropbox_file_id": "admin-import-file",
                "document_type": DocumentType.PRODUCT_REPORT,
                "content_hash": "",
                "original_name": "Импорт из админки.xlsx",
                "dropbox_path": "/reports/admin-import.xlsx",
                "file_size": 0,
                "transactions": [],
            }
        ]
        uploaded_file = SimpleUploadedFile(
            "documents.json",
            json.dumps(payload).encode("utf-8"),
            content_type="application/json",
        )

        response = self.client.post(
            self.add_url,
            {"json_file": uploaded_file},
        )

        self.assertRedirects(response, self.changelist_url)
        self.assertTrue(
            IncomingDocument.objects.filter(
                dropbox_file_id="admin-import-file"
            ).exists()
        )

    def test_export_action_downloads_processed_documents_as_json(self):
        document = IncomingDocument.objects.create(
            document_type=DocumentType.PRODUCT_REPORT,
            dropbox_file_id="admin-export-file",
            original_name="Экспорт.xlsx",
            dropbox_path="/reports/export.xlsx",
            status=IncomingDocument.Status.PROCESSED,
        )

        response = self.client.post(
            self.changelist_url,
            {
                "action": "export_processed_as_json",
                "_selected_action": [str(document.pk)],
                "index": "0",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertRegex(
            response["Content-Disposition"],
            r'attachment; filename="ocr_docs_\d{8}_\d{6}\.json"',
        )
        self.assertEqual(
            json.loads(response.content)[0]["dropbox_file_id"],
            document.dropbox_file_id,
        )


class ClusterNodeTests(TestCase):
    def test_force_override_is_unique(self):
        first = ClusterNode.objects.create(
            node_host="first.example",
            force_override=True,
        )
        second = ClusterNode.objects.create(
            node_host="second.example",
            force_override=True,
        )

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.force_override)
        self.assertTrue(second.force_override)

        first.force_override = True
        first.save()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertTrue(first.force_override)
        self.assertFalse(second.force_override)


class ClusterNodeAdminAvailabilityTests(TestCase):
    def setUp(self):
        self.model_admin = ClusterNodeAdmin(ClusterNode, AdminSite())
        self.request = RequestFactory().get("/admin/integrations/clusternode/")

    def test_changelist_html_renders_current_availability_statuses(self):
        self.create_internal(
            "internal.example",
            visible=["external.example"],
        )
        self.create_external("external.example")
        self.create_internal("stale.example", seen=False)
        user = get_user_model().objects.create_superuser(
            username="cluster-admin",
            email="cluster@example.com",
            password="test-password",
        )
        self.client.force_login(user)

        response = self.client.get(
            reverse("admin:integrations_clusternode_changelist")
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Активен, видит 1 внеш. узлов")
        self.assertContains(
            response,
            "Доступен (виден всем внутренним: 1/1)",
        )
        self.assertContains(response, "Выключен / нет отклика")

    def create_internal(self, host, *, active=True, seen=True, visible=None):
        last_seen = (
            timezone.now() - timedelta(seconds=60)
            if seen
            else timezone.now() - timedelta(seconds=300)
        )
        return ClusterNode.objects.create(
            node_host=host,
            role=ClusterNode.Role.INTERNAL,
            is_active=active,
            last_seen=last_seen,
            visible_external=visible or [],
        )

    def create_external(self, host):
        return ClusterNode.objects.create(
            node_host=host,
            role=ClusterNode.Role.EXTERNAL,
        )

    def statuses(self):
        queryset = self.model_admin.get_queryset(self.request)
        return {
            obj.node_host: self.model_admin.availability_status(obj)
            for obj in queryset
        }

    def test_statuses_render_after_queryset_is_recloned(self):
        live = self.create_internal(
            "live.example",
            visible=["external.example"],
        )
        external = self.create_external("external.example")
        stale = self.create_internal("stale.example", seen=False)

        original_queryset = self.model_admin.get_queryset(self.request)
        recloned_queryset = original_queryset.filter(
            pk__in=[live.pk, external.pk, stale.pk]
        ).order_by("node_host")

        statuses = {
            obj.node_host: self.model_admin.availability_status(obj)
            for obj in recloned_queryset
        }
        self.assertEqual(
            statuses["live.example"],
            "Активен, видит 1 внеш. узлов",
        )
        self.assertEqual(
            statuses["external.example"],
            "Доступен (виден всем внутренним: 1/1)",
        )
        self.assertEqual(statuses["stale.example"], "Выключен / нет отклика")
        self.assertFalse(hasattr(recloned_queryset.first(), "_availability_status"))

    def test_rendering_multiple_nodes_executes_one_live_node_query(self):
        self.create_internal(
            "internal-one.example",
            visible=["external-one.example", "external-two.example"],
        )
        self.create_internal(
            "internal-two.example",
            visible=["external-two.example"],
        )
        self.create_external("external-one.example")
        self.create_external("external-two.example")

        with self.assertNumQueries(2):
            queryset = self.model_admin.get_queryset(self.request)
            statuses = {
                obj.node_host: self.model_admin.availability_status(obj)
                for obj in queryset
            }

        self.assertEqual(len(statuses), 4)

    def test_external_status_when_no_live_internal_nodes(self):
        external = self.create_external("external.example")
        statuses = self.statuses()
        self.assertEqual(
            statuses[external.node_host],
            "Не проверяется (внутренние узлы выключены)",
        )

    def test_external_status_available_to_all_internal_nodes(self):
        self.create_internal(
            "internal-one.example",
            visible=["external.example", "external-two.example"],
        )
        self.create_internal(
            "internal-two.example",
            visible=["external.example"],
        )
        external = self.create_external("external.example")
        statuses = self.statuses()
        self.assertIn(
            "Доступен (виден всем внутренним:",
            statuses[external.node_host],
        )

    def test_external_status_partially_blocked(self):
        self.create_internal(
            "internal-one.example",
            visible=["external.example"],
        )
        self.create_internal(
            "internal-two.example",
            visible=["other.example"],
        )
        external = self.create_external("external.example")
        statuses = self.statuses()
        self.assertEqual(
            statuses[external.node_host],
            "Частично заблокирован (виден 1/2)",
        )

    def test_external_status_blocked_for_internal_nodes(self):
        self.create_internal(
            "internal-one.example",
            visible=["other.example"],
        )
        self.create_internal(
            "internal-two.example",
            visible=["other-two.example"],
        )
        external = self.create_external("external.example")
        statuses = self.statuses()
        self.assertEqual(
            statuses[external.node_host],
            "Заблокирован для внутренних (0/2)",
        )

    def test_internal_status_live_and_stale(self):
        live = self.create_internal(
            "live.example",
            visible=["external-one.example", "external-two.example"],
        )
        stale = self.create_internal(
            "stale.example",
            active=True,
            seen=False,
        )
        statuses = self.statuses()
        self.assertEqual(
            statuses[live.node_host],
            "Активен, видит 2 внеш. узлов",
        )
        self.assertEqual(statuses[stale.node_host], "Выключен / нет отклика")


@override_settings(
    SECURE_SSL_REDIRECT=True,
    SECURE_REDIRECT_EXEMPT=[r"^health/?$"],
)
class HealthEndpointTests(TestCase):
    def test_health_returns_ok_json_without_redirect(self):
        with patch.dict(os.environ, {"NODE_HOST": ""}):
            response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "ok",
                "node_host": "",
            },
        )
