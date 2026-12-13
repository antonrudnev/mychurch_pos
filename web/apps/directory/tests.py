import json
import csv
import io
import os
import tempfile
import zipfile
from pathlib import Path
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.db import DEFAULT_DB_ALIAS
from io import StringIO
from unittest.mock import patch

from .models import Item, ItemType


class DirectoryExportTests(TestCase):
    def setUp(self):
        self.group = ItemType.objects.create(
            name="Группа",
            handle="group",
            is_product_group=True,
            is_open_list=False,
            order_number=1,
        )
        self.category_b = ItemType.objects.create(
            name="Категория Б",
            handle="category-b",
            is_product_group=False,
            is_open_list=True,
            order_number=2,
        )
        self.category_a = ItemType.objects.create(
            name="Категория А",
            handle="category-a",
            is_product_group=False,
            is_open_list=False,
            order_number=1,
        )
        ItemType.objects.filter(pk=self.category_a.pk).update(order_number=1)
        ItemType.objects.filter(pk=self.category_b.pk).update(order_number=2)
        ItemType.objects.filter(pk=self.group.pk).update(order_number=1)
        self.category_a.refresh_from_db()
        self.category_b.refresh_from_db()
        self.group.refresh_from_db()

        position_b = Item.objects.create(
            item_type=self.category_a,
            name="Позиция Б",
            handle="position-b",
            price=Decimal("12.50"),
            is_active=False,
            order_number=2,
        )
        position_a = Item.objects.create(
            item_type=self.category_a,
            name="Позиция А",
            handle="position-a",
            price=None,
            is_active=True,
            order_number=1,
        )
        position_c = Item.objects.create(
            item_type=self.category_b,
            name="Позиция В",
            handle="position-c",
            price=Decimal("0.00"),
            is_active=True,
            order_number=1,
        )
        Item.objects.filter(pk=position_b.pk).update(order_number=2)
        Item.objects.filter(pk=position_a.pk).update(order_number=1)
        Item.objects.filter(pk=position_c.pk).update(order_number=1)

    def read_export_zip(self, archive_bytes):
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as archive:
            self.assertEqual(
                set(archive.namelist()),
                {
                    "01_directory_itemtype.csv",
                    "02_directory_item.csv",
                },
            )
            payloads = {
                name: archive.read(name)
                for name in archive.namelist()
            }
        return payloads

    def test_zip_format_headers_encoding_and_sorting(self):
        from .services.export_data import build_directory_export_zip

        Item.objects.create(
            item_type=self.category_b,
            name="Одинаковая",
            handle="duplicate-2",
            price=None,
            is_active=True,
            order_number=2,
        )
        Item.objects.create(
            item_type=self.category_b,
            name="Одинаковая",
            handle="duplicate-1",
            price=None,
            is_active=False,
            order_number=1,
        )
        Item.objects.filter(handle="duplicate-1").update(order_number=1)
        Item.objects.filter(handle="duplicate-2").update(order_number=2)

        archive_bytes, filename = build_directory_export_zip()
        payloads = self.read_export_zip(archive_bytes)
        self.assertRegex(filename, r"^directory_export_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.zip$")

        for payload in payloads.values():
            self.assertTrue(payload.startswith(b"\xef\xbb\xbf"))

        itemtype_payload = payloads["01_directory_itemtype.csv"].decode(
            "utf-8-sig"
        )
        itemtype_rows = list(csv.DictReader(io.StringIO(itemtype_payload)))
        self.assertEqual(
            list(itemtype_rows[0].keys()),
            [
                "name",
                "handle",
                "is_product_group",
                "is_open_list",
                "order_number",
            ],
        )
        self.assertEqual(
            [row["handle"] for row in itemtype_rows],
            ["category-a", "category-b", "group"],
        )

        item_payload = payloads["02_directory_item.csv"].decode("utf-8-sig")
        item_rows = list(csv.DictReader(io.StringIO(item_payload)))
        self.assertEqual(
            list(item_rows[0].keys()),
            [
                "fk__directory_itemtype__handle",
                "name",
                "handle",
                "price",
                "is_active",
                "order_number",
            ],
        )
        duplicate_rows = [
            row for row in item_rows
            if row["name"] == "Одинаковая"
        ]
        self.assertEqual(
            [row["handle"] for row in duplicate_rows],
            ["duplicate-1", "duplicate-2"],
        )
        self.assertEqual(item_rows[0]["price"], "")

    def test_export_management_command_round_trip(self):
        with tempfile.TemporaryDirectory() as output_dir:
            output_dir = Path(output_dir)
            archive_path = output_dir / "catalog.zip"
            call_command("export_data", output=archive_path)

            extracted_dir = output_dir / "extracted"
            extracted_dir.mkdir()
            with zipfile.ZipFile(archive_path, "r") as archive:
                archive.extractall(extracted_dir)

            itemtype_before = list(
                ItemType.objects.order_by("handle").values(
                    "name",
                    "handle",
                    "is_product_group",
                    "is_open_list",
                    "order_number",
                )
            )
            item_before = list(
                Item.objects.order_by("handle").values(
                    "item_type__handle",
                    "name",
                    "handle",
                    "price",
                    "is_active",
                    "order_number",
                )
            )

            Item.objects.all().delete()
            ItemType.objects.all().delete()
            call_command("upload_data", data_dir=extracted_dir)

            self.assertEqual(
                list(
                    ItemType.objects.order_by("handle").values(
                        "name",
                        "handle",
                        "is_product_group",
                        "is_open_list",
                        "order_number",
                    )
                ),
                itemtype_before,
            )
            self.assertEqual(
                list(
                    Item.objects.order_by("handle").values(
                        "item_type__handle",
                        "name",
                        "handle",
                        "price",
                        "is_active",
                        "order_number",
                    )
                ),
                item_before,
            )

    def test_admin_export_button_and_download(self):
        User = get_user_model()
        user = User.objects.create_user(
            username="directory-admin",
            password="test-password",
            is_staff=True,
        )
        permissions = Permission.objects.filter(
            content_type__app_label="directory",
            codename__in=("view_item", "view_itemtype"),
        )
        user.user_permissions.add(*permissions)
        self.client.force_login(user)

        changelist = self.client.get(reverse("admin:directory_item_changelist"))
        self.assertContains(changelist, "Выгрузить справочник (ZIP)")

        download = self.client.get(
            reverse("admin:directory_item_export_zip")
            + "?is_active__exact=0",
        )
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download["Content-Type"], "application/zip")
        self.assertIn("attachment;", download["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(download.content), "r") as archive:
            item_payload = archive.read("02_directory_item.csv").decode("utf-8-sig")
            item_rows = list(csv.DictReader(io.StringIO(item_payload)))
        self.assertEqual(
            {row["handle"] for row in item_rows},
            {"position-a", "position-b", "position-c"},
        )

    def test_admin_export_denies_missing_view_permissions(self):
        User = get_user_model()
        user = User.objects.create_user(
            username="limited-directory-user",
            password="test-password",
            is_staff=True,
        )
        view_item = Permission.objects.get(
            content_type__app_label="directory",
            codename="view_item",
        )
        user.user_permissions.add(view_item)
        self.client.force_login(user)

        response = self.client.get(
            reverse("admin:directory_item_export_zip")
        )
        self.assertEqual(response.status_code, 403)

        user.user_permissions.clear()
        view_itemtype = Permission.objects.get(
            content_type__app_label="directory",
            codename="view_itemtype",
        )
        user.user_permissions.add(view_itemtype)
        response = self.client.get(
            reverse("admin:directory_item_export_zip")
        )
        self.assertEqual(response.status_code, 403)


class UploadDataCommandTests(TestCase):
    def test_skip_does_not_load_csv_files(self):
        with tempfile.TemporaryDirectory() as data_dir:
            csv_path = Path(data_dir) / "01_directory_itemtype.csv"
            csv_path.write_text(
                "name,handle,is_product_group,is_open_list,order_number\n"
                "Тестовая категория,test-category,0,0,1\n",
                encoding="utf-8",
            )

            call_command("upload_data", skip=True, data_dir=Path(data_dir))

            self.assertFalse(
                ItemType.objects.filter(handle="test-category").exists()
            )

    def test_loads_test_csv_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as data_dir:
            csv_path = Path(data_dir) / "01_directory_itemtype.csv"
            csv_path.write_text(
                "name,handle,is_product_group,is_open_list,order_number\n"
                "Тестовая категория,test-category,0,0,1\n",
                encoding="utf-8",
            )

            stdout = StringIO()
            call_command(
                "upload_data",
                data_dir=Path(data_dir),
                database=DEFAULT_DB_ALIAS,
                stdout=stdout,
            )
            self.assertTrue(
                ItemType.objects.filter(handle="test-category").exists()
            )

            call_command(
                "upload_data",
                data_dir=Path(data_dir),
                database=DEFAULT_DB_ALIAS,
                stdout=stdout,
            )
            self.assertEqual(
                ItemType.objects.filter(handle="test-category").count(),
                1,
            )


class EnsureSuperuserCommandTests(TestCase):
    environment = {
        "DJANGO_SUPERUSER_USERNAME": "initial-admin",
        "DJANGO_SUPERUSER_EMAIL": "admin@example.com",
        "DJANGO_SUPERUSER_PASSWORD": "test-password",
    }

    def test_creates_and_accepts_existing_superuser(self):
        with patch.dict(os.environ, self.environment, clear=False):
            call_command("ensure_superuser")
            call_command("ensure_superuser")

        User = get_user_model()
        user = User.objects.get(username="initial-admin")
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)

    def test_existing_regular_user_raises_command_error(self):
        User = get_user_model()
        User.objects.create_user(
            username="initial-admin",
            email="user@example.com",
            password="test-password",
        )

        with patch.dict(os.environ, self.environment, clear=False):
            with self.assertRaises(CommandError):
                call_command("ensure_superuser")


class DirectoryViewsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='directory-user',
            password='test-password',
        )
        permissions = Permission.objects.filter(
            content_type__app_label='directory',
            codename__in=('view_item', 'view_itemtype'),
        )
        self.user.user_permissions.add(*permissions)
        self.client.force_login(self.user)

    def create_item_type(self, name, handle, **kwargs):
        return ItemType.objects.create(
            name=name,
            handle=handle,
            order_number=ItemType.objects.count() + 1,
            **kwargs,
        )

    def create_item(self, item_type, name, handle, price, is_active=True):
        return Item.objects.create(
            item_type=item_type,
            name=name,
            handle=handle,
            price=price,
            is_active=is_active,
        )

    def test_item_handle_defaults_to_slugified_name(self):
        item_type = self.create_item_type('Catalog test type', 'catalog-test-type')

        item = Item.objects.create(
            item_type=item_type,
            name='Catalog test donation',
            price=None,
        )

        self.assertEqual(item.handle, 'catalog-test-donation')

    def test_item_handle_supports_unicode_and_duplicate_names(self):
        item_type = self.create_item_type(
            'Каталог кириллица',
            'catalog-unicode-handles',
        )

        first_item = Item.objects.create(
            item_type=item_type,
            name='Тестовая свеча',
            price=Decimal('5.00'),
        )
        second_item = Item.objects.create(
            item_type=item_type,
            name='Тестовая свеча',
            price=Decimal('5.00'),
        )
        third_item = Item.objects.create(
            item_type=item_type,
            name='!!!',
            price=Decimal('5.00'),
        )

        self.assertEqual(first_item.handle, 'тестовая-свеча')
        self.assertEqual(second_item.handle, 'тестовая-свеча-2')
        self.assertEqual(third_item.handle, 'item')

    def grant_permission(self, codename):
        permission = Permission.objects.get(
            content_type__app_label='directory',
            codename=codename,
        )
        self.user.user_permissions.add(permission)

    def remove_permission(self, codename):
        permission = Permission.objects.get(
            content_type__app_label='directory',
            codename=codename,
        )
        self.user.user_permissions.remove(permission)

    def test_home_lists_product_groups_and_types_with_nonzero_price_items(self):
        product_group = self.create_item_type(
            'Каталог тестовая группа товаров',
            'catalog-test-product-group',
            is_product_group=True,
        )
        priced_type = self.create_item_type('Каталог тест платные позиции', 'catalog-test-priced')
        zero_price_type = self.create_item_type('Каталог тест бесплатные позиции', 'catalog-test-free')
        no_price_type = self.create_item_type('Каталог тест без цены', 'catalog-test-no-price')
        self.create_item(
            priced_type,
            'Каталог тест платная позиция',
            'catalog-test-priced-item',
            Decimal('5.00'),
            is_active=False,
        )
        self.create_item(
            zero_price_type,
            'Каталог тест бесплатная позиция',
            'catalog-test-free-item',
            Decimal('0.00'),
        )
        self.create_item(
            no_price_type,
            'Каталог тест позиция без цены',
            'catalog-test-no-price-item',
            None,
        )

        response = self.client.get(reverse('directory:home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, product_group.name)
        self.assertContains(response, priced_type.name)
        self.assertNotContains(response, zero_price_type.name)
        self.assertNotContains(response, no_price_type.name)
        self.assertContains(
            response,
            f'href="{reverse("directory:item_type_detail", args=[priced_type.pk])}"',
        )

    def test_item_type_detail_shows_name_type_price_and_active_status(self):
        item_type = self.create_item_type('Каталог тест пожертвования', 'catalog-test-donations')
        item = self.create_item(
            item_type,
            'Каталог тест на ремонт',
            'catalog-test-repair-donation',
            Decimal('25.50'),
            is_active=False,
        )

        response = self.client.get(
            reverse('directory:item_type_detail', args=[item_type.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, item.name)
        self.assertContains(response, item_type.name)
        self.assertContains(response, '25')
        self.assertContains(response, 'Недоступно')

    def test_item_type_detail_shows_only_items_with_nonzero_prices(self):
        item_type = self.create_item_type(
            'Каталог цены',
            'catalog-price-filter',
        )
        priced_item = self.create_item(
            item_type,
            'Каталог позиция с ценой',
            'catalog-priced-item',
            Decimal('25.50'),
        )
        self.create_item(
            item_type,
            'Каталог позиция нулевая',
            'catalog-zero-price-item',
            Decimal('0.00'),
        )
        self.create_item(
            item_type,
            'Каталог позиция без цены',
            'catalog-no-price-item',
            None,
        )

        response = self.client.get(
            reverse('directory:item_type_detail', args=[item_type.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, priced_item.name)
        self.assertNotContains(response, 'Каталог позиция нулевая')
        self.assertNotContains(response, 'Каталог позиция без цены')

    def test_item_type_detail_uses_five_item_pagination(self):
        item_type = self.create_item_type('Каталог тест пагинация', 'catalog-test-pagination')
        items = [
            self.create_item(
                item_type,
                f'Каталог позиция {index}',
                f'catalog-pagination-{index}',
                Decimal('1.00'),
            )
            for index in range(7)
        ]
        detail_url = reverse('directory:item_type_detail', args=[item_type.pk])

        first_page = self.client.get(detail_url)
        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.context['paginator'].per_page, 5)
        self.assertEqual(first_page.context['page_obj'].object_list.count(), 5)
        self.assertContains(first_page, items[0].name)
        self.assertContains(first_page, 'page=2')
        self.assertNotContains(first_page, items[6].name)

        second_page = self.client.get(detail_url, {'page': 2})
        self.assertEqual(second_page.context['page_obj'].object_list.count(), 2)
        self.assertContains(second_page, items[6].name)
        self.assertNotContains(second_page, items[0].name)

    def test_item_rows_link_to_item_detail(self):
        item_type = self.create_item_type('Каталог тест ссылки', 'catalog-test-links')
        item = self.create_item(
            item_type,
            'Каталог ссылка позиция',
            'catalog-link-item',
            Decimal('4.00'),
        )

        response = self.client.get(
            reverse('directory:item_type_detail', args=[item_type.pk])
        )

        self.assertContains(
            response,
            f'href="{reverse("directory:item_detail", args=[item.pk])}?page=1"',
        )

    def test_item_detail_edits_type_name_price_and_order_number(self):
        self.grant_permission('change_item')
        self.grant_permission('change_itemtype')
        item_type = self.create_item_type('Каталог исходный тип', 'catalog-source-type')
        new_type = self.create_item_type('Каталог новый тип', 'catalog-new-type')
        item = self.create_item(
            item_type,
            'Каталог старая позиция',
            'catalog-edit-item',
            Decimal('3.00'),
        )

        detail_url = reverse('directory:item_detail', args=[item.pk])
        response = self.client.post(
            f'{detail_url}?page=2',
            {
                'action': 'save',
                'item_type': new_type.pk,
                'name': 'Каталог новая позиция',
                'price': '19.25',
                'order_number': '7',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            f'{reverse("directory:item_type_detail", args=[item_type.pk])}?page=2',
        )
        item.refresh_from_db()
        self.assertEqual(item.item_type, new_type)
        self.assertEqual(item.name, 'Каталог новая позиция')
        self.assertEqual(item.price, Decimal('19.25'))
        self.assertEqual(item.order_number, 7)

    def test_item_detail_price_permission_only_changes_price(self):
        self.grant_permission('change_item_price')
        item_type = self.create_item_type(
            'Каталог изменение цены',
            'catalog-price-permission',
        )
        item = self.create_item(
            item_type,
            'Каталог только цена',
            'catalog-price-only',
            Decimal('3.00'),
        )
        original_order_number = item.order_number
        detail_url = reverse('directory:item_detail', args=[item.pk])

        get_response = self.client.get(detail_url)

        self.assertContains(get_response, 'name="price"')
        self.assertContains(get_response, 'Каталог только цена')
        self.assertNotContains(get_response, 'name="name"')
        self.assertNotContains(get_response, 'name="order_number"')

        post_response = self.client.post(
            detail_url,
            {
                'action': 'save',
                'item_type': '',
                'name': 'Подмененное название',
                'price': '19.25',
                'order_number': '7',
            },
        )

        self.assertEqual(post_response.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.item_type, item_type)
        self.assertEqual(item.name, 'Каталог только цена')
        self.assertEqual(item.price, Decimal('19.25'))
        self.assertEqual(item.order_number, original_order_number)

    def test_item_type_is_read_only_without_change_itemtype_permission(self):
        self.grant_permission('change_item')
        item_type = self.create_item_type(
            'Каталог неизменяемая категория',
            'catalog-fixed-category',
        )
        other_type = self.create_item_type(
            'Каталог поддельная категория',
            'catalog-forged-category',
        )
        item = self.create_item(
            item_type,
            'Каталог редактирование без категории',
            'catalog-edit-no-category',
            Decimal('3.00'),
        )
        detail_url = reverse('directory:item_detail', args=[item.pk])

        get_response = self.client.get(detail_url)
        self.assertContains(get_response, 'Каталог')
        self.assertContains(get_response, item_type.name)
        self.assertNotContains(get_response, 'name="item_type"')

        post_response = self.client.post(
            detail_url,
            {
                'action': 'save',
                'item_type': other_type.pk,
                'name': 'Обновленное название',
                'price': '19.25',
                'order_number': '7',
            },
        )

        self.assertEqual(post_response.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.item_type, item_type)
        self.assertEqual(item.name, 'Обновленное название')
        self.assertEqual(item.price, Decimal('19.25'))
        self.assertEqual(item.order_number, 7)

    def test_item_detail_return_link_keeps_items_list_page(self):
        item_type = self.create_item_type(
            'Каталог возврат страницы',
            'catalog-return-page',
        )
        item = self.create_item(
            item_type,
            'Каталог возврат позиция',
            'catalog-return-item',
            Decimal('3.00'),
        )

        response = self.client.get(
            f'{reverse("directory:item_detail", args=[item.pk])}?page=2'
        )

        self.assertContains(
            response,
            f'href="{reverse("directory:item_type_detail", args=[item_type.pk])}?page=2"',
        )

    def test_toggle_active_keeps_item_list_page_for_return(self):
        self.grant_permission('delete_item')
        item_type = self.create_item_type(
            'Каталог переключение страницы',
            'catalog-toggle-page',
        )
        item = self.create_item(
            item_type,
            'Каталог позиция переключение',
            'catalog-toggle-page-item',
            Decimal('3.00'),
        )
        detail_url = reverse('directory:item_detail', args=[item.pk])
        detail_url_with_page = f'{detail_url}?page=2'

        detail_response = self.client.get(detail_url_with_page)
        self.assertContains(
            detail_response,
            f'action="{detail_url_with_page}"',
        )

        toggle_response = self.client.post(
            detail_url_with_page,
            {'action': 'toggle_active'},
            follow=False,
        )

        self.assertEqual(toggle_response.status_code, 302)
        self.assertEqual(toggle_response.url, detail_url_with_page)
        detail_response = self.client.get(toggle_response.url)
        self.assertContains(
            detail_response,
            f'href="{reverse("directory:item_type_detail", args=[item_type.pk])}?page=2"',
        )

    def test_item_detail_rejects_edits_without_change_permission(self):
        item_type = self.create_item_type('Каталог без прав', 'catalog-no-change')
        item = self.create_item(
            item_type,
            'Каталог неизменная позиция',
            'catalog-unchanged-item',
            Decimal('3.00'),
        )

        response = self.client.post(
            reverse('directory:item_detail', args=[item.pk]),
            {
                'action': 'save',
                'item_type': item_type.pk,
                'name': 'Измененное',
                'price': '19.25',
                'order_number': '7',
            },
        )

        self.assertEqual(response.status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.name, 'Каталог неизменная позиция')
        self.assertEqual(item.price, Decimal('3.00'))

    def test_item_detail_can_activate_and_deactivate_with_change_permission(self):
        self.grant_permission('delete_item')
        item_type = self.create_item_type('Каталог статус', 'catalog-status')
        item = self.create_item(
            item_type,
            'Каталог позиция статуса',
            'catalog-status-item',
            Decimal('3.00'),
            is_active=False,
        )
        detail_url = reverse('directory:item_detail', args=[item.pk])

        response = self.client.post(detail_url, {'action': 'toggle_active'})

        self.assertRedirects(response, detail_url)
        item.refresh_from_db()
        self.assertTrue(item.is_active)
        detail_response = self.client.get(detail_url)
        self.assertContains(detail_response, 'name="action" value="toggle_active"')
        self.assertNotContains(detail_response, 'name="action" value="save"')

        response = self.client.post(detail_url, {'action': 'toggle_active'})

        self.assertRedirects(response, detail_url)
        item.refresh_from_db()
        self.assertFalse(item.is_active)

    def test_item_detail_rejects_status_change_without_delete_permission(self):
        self.grant_permission('change_item')
        item_type = self.create_item_type('Каталог статус без прав', 'catalog-status-no-change')
        item = self.create_item(
            item_type,
            'Каталог защищенная позиция',
            'catalog-protected-item',
            Decimal('3.00'),
        )

        response = self.client.post(
            reverse('directory:item_detail', args=[item.pk]),
            {'action': 'toggle_active'},
        )

        self.assertEqual(response.status_code, 403)
        item.refresh_from_db()
        self.assertTrue(item.is_active)

    def test_item_detail_can_change_status_with_delete_permission_only(self):
        self.grant_permission('delete_item')
        item_type = self.create_item_type(
            'Каталог только удаление',
            'catalog-delete-only',
        )
        item = self.create_item(
            item_type,
            'Каталог позиция удаление',
            'catalog-delete-only-item',
            Decimal('3.00'),
            is_active=False,
        )
        detail_url = reverse('directory:item_detail', args=[item.pk])

        response = self.client.post(detail_url, {'action': 'toggle_active'})

        self.assertRedirects(response, detail_url)
        item.refresh_from_db()
        self.assertTrue(item.is_active)

    def test_directory_views_require_view_item_permission(self):
        self.remove_permission('view_itemtype')
        self.remove_permission('view_item')

        home_response = self.client.get(reverse('directory:home'))
        detail_response = self.client.get(
            reverse('directory:item_type_detail', args=[1])
        )

        self.assertEqual(home_response.status_code, 403)
        self.assertEqual(detail_response.status_code, 403)

    def test_view_itemtype_permission_allows_type_pages_without_item_details(self):
        self.remove_permission('view_item')
        item_type = self.create_item_type(
            'Каталог только тип просмотр',
            'catalog-type-view-only',
            is_product_group=True,
        )
        item = self.create_item(
            item_type,
            'Каталог закрытая карточка',
            'catalog-type-view-item',
            Decimal('2.00'),
        )

        list_response = self.client.get(reverse('directory:home'))
        type_response = self.client.get(
            reverse('directory:item_type_detail', args=[item_type.pk])
        )
        item_response = self.client.get(
            reverse('directory:item_detail', args=[item.pk])
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(type_response.status_code, 200)
        self.assertContains(type_response, item.name)
        self.assertNotContains(
            type_response,
            f'href="{reverse("directory:item_detail", args=[item.pk])}?page=1"',
        )
        self.assertEqual(item_response.status_code, 403)

    def test_item_view_permission_allows_item_details_without_type_pages(self):
        self.remove_permission('view_itemtype')
        item_type = self.create_item_type(
            'Каталог item view тип',
            'catalog-item-view-type',
        )
        item = self.create_item(
            item_type,
            'Каталог item view позиция',
            'catalog-item-view-item',
            Decimal('2.00'),
        )

        item_response = self.client.get(
            reverse('directory:item_detail', args=[item.pk])
        )

        self.assertEqual(item_response.status_code, 200)
        self.assertNotContains(
            item_response,
            f'href="{reverse("directory:item_type_detail", args=[item_type.pk])}"',
        )
        self.assertEqual(
            self.client.get(reverse('directory:home')).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                reverse('directory:item_type_detail', args=[item_type.pk])
            ).status_code,
            403,
        )

    def test_item_reorder_preserves_nonconsecutive_numbers_and_ignores_hidden_items(self):
        self.grant_permission('change_item')
        item_type = self.create_item_type(
            'Каталог сортировка позиций',
            'catalog-item-reorder',
        )
        first_item = self.create_item(
            item_type,
            'Каталог сортировка первая',
            'catalog-item-reorder-first',
            Decimal('3.00'),
        )
        second_item = self.create_item(
            item_type,
            'Каталог сортировка вторая',
            'catalog-item-reorder-second',
            Decimal('5.00'),
        )
        hidden_zero_price_item = self.create_item(
            item_type,
            'Каталог сортировка нулевая',
            'catalog-item-reorder-zero',
            Decimal('0.00'),
        )
        hidden_no_price_item = self.create_item(
            item_type,
            'Каталог сортировка без цены',
            'catalog-item-reorder-no-price',
            None,
        )
        Item.objects.filter(pk=first_item.pk).update(order_number=4)
        Item.objects.filter(pk=second_item.pk).update(order_number=12)
        Item.objects.filter(pk=hidden_zero_price_item.pk).update(order_number=1)
        Item.objects.filter(pk=hidden_no_price_item.pk).update(order_number=2)

        response = self.client.post(
            reverse('directory:item_reorder', args=[item_type.pk]),
            data=json.dumps({'ids': [second_item.pk, first_item.pk]}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        first_item.refresh_from_db()
        second_item.refresh_from_db()
        hidden_zero_price_item.refresh_from_db()
        hidden_no_price_item.refresh_from_db()
        self.assertEqual(first_item.order_number, 12)
        self.assertEqual(second_item.order_number, 4)
        self.assertEqual(hidden_zero_price_item.order_number, 1)
        self.assertEqual(hidden_no_price_item.order_number, 2)

    def test_item_reorder_renumbers_duplicate_existing_numbers(self):
        self.grant_permission('change_item')
        item_type = self.create_item_type(
            'Каталог дубли сортировки',
            'catalog-item-reorder-duplicates',
        )
        first_item = self.create_item(
            item_type,
            'Каталог дубль первая позиция',
            'catalog-item-reorder-duplicate-first',
            Decimal('3.00'),
        )
        second_item = self.create_item(
            item_type,
            'Каталог дубль вторая позиция',
            'catalog-item-reorder-duplicate-second',
            Decimal('5.00'),
        )
        Item.objects.filter(pk__in=[first_item.pk, second_item.pk]).update(
            order_number=9
        )

        response = self.client.post(
            reverse('directory:item_reorder', args=[item_type.pk]),
            data=json.dumps({'ids': [second_item.pk, first_item.pk]}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        first_item.refresh_from_db()
        second_item.refresh_from_db()
        self.assertEqual(second_item.order_number, 1)
        self.assertEqual(first_item.order_number, 2)

    def test_item_reorder_page_shows_visible_items_and_detail_link(self):
        self.grant_permission('change_item')
        item_type = self.create_item_type(
            'Каталог страница сортировки',
            'catalog-item-reorder-page',
        )
        first_item = self.create_item(
            item_type,
            'Каталог видимая позиция первая',
            'catalog-item-reorder-page-first',
            Decimal('3.00'),
        )
        self.create_item(
            item_type,
            'Каталог видимая позиция вторая',
            'catalog-item-reorder-page-second',
            Decimal('5.00'),
        )
        self.create_item(
            item_type,
            'Каталог скрытая позиция',
            'catalog-item-reorder-page-hidden',
            None,
        )

        reorder_url = reverse('directory:item_reorder', args=[item_type.pk])
        response = self.client.get(reorder_url)
        detail_response = self.client.get(
            reverse('directory:item_type_detail', args=[item_type.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['items'].count(), 2)
        self.assertContains(response, first_item.name)
        self.assertNotContains(response, 'Каталог скрытая позиция')
        self.assertContains(response, f'data-reorder-url="{reorder_url}"')
        self.assertContains(detail_response, f'href="{reorder_url}"')
