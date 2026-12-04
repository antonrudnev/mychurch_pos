from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from directory.models import Item, ItemType
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from integrations.models import DocumentType, IncomingDocument

from .models import IncomingTransaction, Transaction


class TransactionViewsTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username='cashier',
            password='test-password',
        )
        self.other_user = user_model.objects.create_user(
            username='other-cashier',
            password='test-password',
        )
        self.item_type = ItemType.objects.create(
            name='Тестовая категория',
            handle='test-category',
            order_number=1,
        )
        self.item = Item.objects.create(
            item_type=self.item_type,
            name='Тестовая позиция',
            handle='test-item',
            price=Decimal('12.50'),
            order_number=1,
        )
        self.grant_permission(self.user, 'view_transaction')
        self.grant_permission(self.user, 'add_transaction')
        self.client.force_login(self.user)

    def grant_permission(self, user, codename):
        permission = Permission.objects.get(
            content_type__app_label='transactions',
            codename=codename,
        )
        user.user_permissions.add(permission)

    def grant_directory_permission(self, user, codename):
        permission = Permission.objects.get(
            content_type__app_label='directory',
            codename=codename,
        )
        user.user_permissions.add(permission)

    def create_transaction(self, cashier, item=None):
        return Transaction.objects.create(
            cashier=cashier,
            item=item or self.item,
            price=Decimal('12.50'),
            quantity=1,
        )

    def create_incoming_document(self):
        return IncomingDocument.objects.create(
            document_type=DocumentType.PRODUCT_REPORT,
            dropbox_file_id='incoming-test-file',
            original_name='Ведомость.xlsx',
            dropbox_path='/reports/Ведомость.xlsx',
            local_file='dropbox/Ведомость.xlsx',
        )

    def create_incoming_transaction(
        self,
        document,
        *,
        item=None,
        use_default_item=True,
        raw_name='Распознанная позиция',
        raw_counts=None,
        quantity=1,
        price=Decimal('12.50'),
        report_date=None,
        row_number=1,
    ):
        return IncomingTransaction.objects.create(
            document=document,
            item=self.item if use_default_item else item,
            raw_name=raw_name,
            raw_counts=[quantity] if raw_counts is None else raw_counts,
            quantity=quantity,
            price=price,
            report_date=report_date,
            row_number=row_number,
        )

    def test_home_page_shows_the_two_main_actions(self):
        response = self.client.get(reverse('transactions:home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Мои транзакции')
        self.assertContains(response, 'Создать транзакцию')
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_list")}"',
        )
        self.assertContains(
            response,
            f'href="{reverse("transactions:item_type_select")}"',
        )

    def test_transaction_list_shows_only_current_users_transactions(self):
        own_transaction = self.create_transaction(self.user)
        other_transaction = self.create_transaction(self.other_user)

        response = self.client.get(reverse('transactions:transaction_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(own_transaction.item.name))
        self.assertNotContains(response, str(other_transaction.cashier.username))

    def test_transaction_list_search_is_case_insensitive_and_preserves_query(self):
        matching_transactions = [
            self.create_transaction(self.user)
            for _ in range(11)
        ]
        other_item = Item.objects.create(
            item_type=self.item_type,
            name='Другая позиция',
            handle='other-search-item',
            price=Decimal('12.50'),
        )
        self.create_transaction(self.user, item=other_item)

        response = self.client.get(
            reverse('transactions:transaction_list'),
            {
                'q': 'тЕСТОВАЯ',
                'page': '2',
                'custom_filter': 'active',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['is_paginated'])
        self.assertEqual(response.context['paginator'].count, 11)
        self.assertEqual(
            response.context['list_query_prefix'],
            f'{urlencode({"q": "тЕСТОВАЯ"})}&',
        )
        self.assertEqual(
            response.context['reset_search_url'],
            reverse('transactions:transaction_list'),
        )
        self.assertContains(response, 'collapseTransactionSearch')
        self.assertContains(response, 'name="q"')
        self.assertContains(response, 'value="тЕСТОВАЯ"')
        self.assertContains(
            response,
            f'href="?{urlencode({"q": "тЕСТОВАЯ"})}&amp;page=1'
            '&amp;custom_filter=active"',
        )
        self.assertContains(
            response,
            f'href="?{urlencode({"q": "тЕСТОВАЯ"})}&amp;page='
            f'{response.context["paginator"].num_pages}'
            '&amp;custom_filter=active"',
        )
        self.assertContains(
            response,
            f'href="?{urlencode({"q": "тЕСТОВАЯ"})}&amp;page=3'
            '&amp;custom_filter=active"',
        )
        listed_transaction = response.context['transactions'][0]
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[listed_transaction.pk])}?'
            f'{urlencode({"q": "тЕСТОВАЯ"})}&amp;page=2"',
        )
        empty_response = self.client.get(
            reverse('transactions:transaction_list'),
            {'q': 'Несуществующая позиция'},
        )
        self.assertContains(empty_response, 'По вашему запросу ничего не найдено')

        self.grant_permission(self.user, 'change_transaction')
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[matching_transactions[0].pk],
        )
        save_response = self.client.post(
            f'{manage_url}?q=%D1%82%D0%95%D0%A1%D0%A2%D0%9E%D0%92%D0%90%D0%AF&page=2',
            {'action': 'save', 'price': '12.50', 'quantity': '1'},
        )
        self.assertRedirects(
            save_response,
            f'{reverse("transactions:transaction_list")}?'
            f'{urlencode({"q": "тЕСТОВАЯ", "page": "2"})}',
            fetch_redirect_response=False,
        )

    def test_verification_search_query_survives_save_and_toggle(self):
        self.grant_permission(self.user, 'verify_transaction')
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)
        transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 12))
        transaction.save(update_fields=['created_at'])
        review_params = {
            'unverified': '1',
            'date_from': '2025-01-02',
            'date_to': '2025-01-02',
            'preset': 'last-week',
            'report_handle': 'cash-report',
            'q': 'ТЕСТОВАЯ',
            'page': '1',
        }
        review_filter_params = {
            key: value
            for key, value in review_params.items()
            if key not in ('q', 'page')
        }
        review_list_params = {
            **review_filter_params,
            'q': review_params['q'],
        }
        review_list_response = self.client.get(
            reverse('transactions:transaction_list'),
            review_list_params,
        )
        self.assertEqual(review_list_response.status_code, 200)
        self.assertEqual(
            review_list_response.context['reset_search_url'],
            f'{reverse("transactions:transaction_list")}?'
            f'{urlencode(review_filter_params)}',
        )
        review_query = urlencode(review_params)
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[transaction.pk],
        )

        response = self.client.post(
            f'{manage_url}?{review_query}',
            {
                'action': 'save_and_verify',
                'price': '12.50',
                'quantity': '1',
            },
        )

        self.assertRedirects(
            response,
            f'{reverse("transactions:transaction_list")}?{review_query}',
            fetch_redirect_response=False,
        )
        toggle_response = self.client.post(
            f'{manage_url}?{review_query}',
            {'action': 'toggle_verification'},
        )
        self.assertRedirects(
            toggle_response,
            f'{manage_url}?{review_query}',
            fetch_redirect_response=False,
        )

    def test_user_with_view_all_permission_sees_other_cashiers_transactions(self):
        self.grant_permission(self.user, 'view_all_transactions')
        other_transaction = self.create_transaction(self.other_user)

        response = self.client.get(reverse('transactions:transaction_list'))

        self.assertContains(response, str(other_transaction.item.name))
        self.assertContains(response, str(self.other_user.username))

    def test_verification_review_lists_only_unverified_transactions_in_selected_period(self):
        self.grant_permission(self.user, 'verify_transaction')
        self.user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label='reports',
                codename='add_report',
            )
        )
        product_type = ItemType.objects.create(
            name='Товарная группа',
            handle='verification-review-product',
            is_product_group=True,
        )
        product_item = Item.objects.create(
            item_type=product_type,
            name='Товар для проверки',
            handle='verification-review-product-item',
            price=Decimal('12.50'),
        )
        matching_transaction = self.create_transaction(
            self.user,
            item=product_item,
        )
        matching_transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 12))
        matching_transaction.save(update_fields=['created_at'])

        verified_transaction = self.create_transaction(self.user)
        verified_transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 13))
        verified_transaction.is_verified = True
        verified_transaction.save(update_fields=['created_at', 'is_verified'])

        outside_range_transaction = self.create_transaction(self.other_user)
        outside_range_transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 3, 12)
        )
        outside_range_transaction.save(update_fields=['created_at'])

        other_cashier_transaction = self.create_transaction(
            self.other_user,
            item=product_item,
        )
        other_cashier_transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 2, 14)
        )
        other_cashier_transaction.save(update_fields=['created_at'])

        non_product_transaction = self.create_transaction(self.user)
        non_product_transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 2, 15)
        )
        non_product_transaction.save(update_fields=['created_at'])

        response = self.client.get(
            reverse('transactions:transaction_list'),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
                'preset': 'last-week',
                'report_handle': 'product-report',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Проверьте эти транзакции')
        self.assertContains(response, other_cashier_transaction.cashier.username)
        listed_ids = {
            transaction.pk
            for transaction in response.context['transactions']
        }
        self.assertEqual(
            listed_ids,
            {matching_transaction.pk, other_cashier_transaction.pk},
        )
        self.assertNotIn(non_product_transaction.pk, listed_ids)
        self.assertEqual(response.context['paginator'].count, 2)
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[matching_transaction.pk])}?unverified=1&amp;date_from=2025-01-02&amp;date_to=2025-01-02&amp;preset=last-week&amp;report_handle=product-report&amp;page=1"',
        )
        self.assertContains(
            response,
            'select_period=1&amp;preserve_dates=1&amp;preset=last-week&amp;date_from=2025-01-02&amp;date_to=2025-01-02&amp;report_handle=product-report',
        )
        self.assertContains(
            response,
            f'href="{reverse("reports:generate_report", args=["product-report"])}?date_from=2025-01-02&amp;date_to=2025-01-02&amp;preset=last-week&amp;skip_unverified_check=1&amp;report_handle=product-report"',
        )
        self.assertContains(response, 'Продолжить без проверки')

        manage_response = self.client.get(
            reverse(
                'transactions:transaction_manage',
                args=[matching_transaction.pk],
            ),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
                'preset': 'last-week',
                'report_handle': 'product-report',
                'page': '1',
            },
        )
        self.assertContains(
            manage_response,
            f'href="{reverse("transactions:transaction_list")}?unverified=1&amp;date_from=2025-01-02&amp;date_to=2025-01-02&amp;preset=last-week&amp;report_handle=product-report&amp;page=1"',
        )

    def test_candle_review_filters_and_uses_candle_report(self):
        self.grant_permission(self.user, 'verify_transaction')
        self.user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label='reports',
                codename='add_report',
            )
        )
        candle_type, _ = ItemType.objects.get_or_create(
            handle='candle',
            defaults={'name': 'Свечи для проверки'},
        )
        candle_item = Item.objects.create(
            item_type=candle_type,
            name='Свеча для проверки',
            handle='verification-review-candle-item',
            price=Decimal('5.00'),
        )
        candle_transaction = self.create_transaction(
            self.user,
            item=candle_item,
        )
        candle_transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 2, 12)
        )
        candle_transaction.save(update_fields=['created_at'])

        non_candle_transaction = self.create_transaction(self.user)
        non_candle_transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 2, 13)
        )
        non_candle_transaction.save(update_fields=['created_at'])

        response = self.client.get(
            reverse('transactions:transaction_list'),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
                'preset': 'last-week',
                'report_handle': 'candle-report',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {transaction.pk for transaction in response.context['transactions']},
            {candle_transaction.pk},
        )
        self.assertEqual(response.context['report_handle'], 'candle-report')
        self.assertContains(
            response,
            f'href="{reverse("reports:generate_report", args=["candle-report"])}?date_from=2025-01-02&amp;date_to=2025-01-02&amp;preset=last-week&amp;skip_unverified_check=1&amp;report_handle=candle-report"',
        )
        self.assertContains(
            response,
            'select_period=1&amp;preserve_dates=1&amp;preset=last-week&amp;date_from=2025-01-02&amp;date_to=2025-01-02&amp;report_handle=candle-report',
        )

    def test_unknown_review_report_handle_falls_back_to_cash_report(self):
        self.grant_permission(self.user, 'verify_transaction')
        self.user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label='reports',
                codename='add_report',
            )
        )

        response = self.client.get(
            reverse('transactions:transaction_list'),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
                'report_handle': 'unknown-report',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['report_handle'], 'cash-report')
        self.assertIn(
            reverse('reports:generate_report', args=['cash-report']),
            response.context['proceed_report_url'],
        )
        self.assertIn(
            reverse('reports:generate_report', args=['cash-report']),
            response.context['report_return_url'],
        )

    def test_verification_review_requires_verify_permission_and_valid_dates(self):
        url = reverse('transactions:transaction_list')
        query = {'unverified': '1', 'date_from': '2025-01-02', 'date_to': '2025-01-02'}

        response = self.client.get(url, query)

        self.assertEqual(response.status_code, 403)

        self.grant_permission(self.user, 'verify_transaction')
        response = self.client.get(
            url,
            {'unverified': '1', 'date_from': 'invalid', 'date_to': '2025-01-02'},
        )

        self.assertEqual(response.status_code, 400)

    def test_report_creator_can_review_and_edit_own_unverified_transactions(self):
        reports_permission = Permission.objects.get(
            content_type__app_label='reports',
            codename='add_report',
        )
        self.user.user_permissions.add(reports_permission)
        self.grant_permission(self.user, 'change_transaction')
        self.user.user_permissions.remove(
            Permission.objects.get(
                content_type__app_label='transactions',
                codename='view_transaction',
            )
        )
        own_transaction = self.create_transaction(self.user)
        own_transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 12))
        own_transaction.save(update_fields=['created_at'])
        other_transaction = self.create_transaction(self.other_user)
        other_transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 13))
        other_transaction.save(update_fields=['created_at'])

        response = self.client.get(
            reverse('transactions:transaction_list'),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[own_transaction.pk])}?unverified=1&amp;date_from=2025-01-02&amp;date_to=2025-01-02&amp;preset=custom&amp;report_handle=cash-report&amp;page=1"',
        )
        self.assertNotContains(response, str(other_transaction.cashier.username))
        self.assertNotContains(response, 'Продолжить без проверки')

        self.grant_permission(self.user, 'view_all_transactions')
        all_transactions_response = self.client.get(
            reverse('transactions:transaction_list'),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
            },
        )
        self.assertContains(
            all_transactions_response,
            str(other_transaction.cashier.username),
        )

        manage_response = self.client.get(
            reverse('transactions:transaction_manage', args=[own_transaction.pk]),
            {
                'unverified': '1',
                'date_from': '2025-01-02',
                'date_to': '2025-01-02',
            },
        )
        self.assertEqual(manage_response.status_code, 200)
        self.assertTrue(manage_response.context['can_change_transaction'])

    def test_transaction_name_links_to_manage_page_when_user_can_change(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.get(reverse('transactions:transaction_list'))

        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[transaction.id])}?page=1"',
        )

    def test_manage_page_shows_transaction_details_and_editable_fields(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.item.name)
        self.assertContains(response, self.item_type.name)
        self.assertContains(response, 'name="price"')
        self.assertContains(response, 'name="quantity"')
        self.assertNotContains(response, 'name="item"')
        self.assertNotContains(response, 'name="cashier"')

    def test_manage_page_shows_transaction_data_as_labels_without_change_permission(self):
        transaction = self.create_transaction(self.user)

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Сумма')
        self.assertRegex(response.content.decode(), r'12[.,]50')
        self.assertContains(response, 'Количество')
        self.assertContains(
            response,
            '<dd class="fw-bold mb-0">1</dd>',
            html=True,
        )
        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="price"')
        self.assertNotContains(response, 'name="quantity"')

    def test_view_only_user_can_open_transaction_from_list(self):
        transaction = self.create_transaction(self.user)

        response = self.client.get(reverse('transactions:transaction_list'))

        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[transaction.id])}?page=1"',
        )

    def test_manage_page_edits_price_and_quantity_with_change_permission(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'save', 'price': '20.75', 'quantity': '4'},
        )

        self.assertRedirects(response, reverse('transactions:transaction_list'))
        transaction.refresh_from_db()
        self.assertEqual(transaction.price, Decimal('20.75'))
        self.assertEqual(transaction.quantity, 4)

    def test_manage_page_edits_date_for_any_transaction_type_and_preserves_time(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)
        transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 2, 12, 30, 45)
        )
        transaction.save(update_fields=['created_at'])
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[transaction.pk],
        )

        response = self.client.get(manage_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="created-at-display"')
        self.assertContains(response, 'id="created-at-editor" class="text-end" hidden')
        self.assertContains(response, 'type="date"')
        self.assertContains(response, 'lang="ru"')
        self.assertContains(response, 'data-date=""')
        self.assertContains(response, 'name="created_at"')
        self.assertContains(response, 'value="2025-01-02"')
        self.assertContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="action" value="save_created_at"')

        response = self.client.post(
            manage_url,
            {
                'action': 'save',
                'created_at': '2025-02-03',
                'price': '12.50',
                'quantity': '1',
            },
        )

        self.assertRedirects(response, reverse('transactions:transaction_list'))
        transaction.refresh_from_db()
        self.assertEqual(
            timezone.localtime(transaction.created_at),
            timezone.make_aware(datetime(2025, 2, 3, 12, 30, 45)),
        )

    def test_transaction_date_edit_requires_change_permission(self):
        bank_receipt = Item.objects.get(handle='bank-receipt')
        transaction = self.create_transaction(self.user, item=bank_receipt)
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[transaction.pk],
        )

        response = self.client.get(manage_url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="created-at-display"')
        self.assertNotContains(response, 'name="created_at"')

        response = self.client.post(
            manage_url,
            {
                'action': 'save',
                'created_at': '2025-02-03',
                'price': '12.50',
                'quantity': '1',
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_verified_transaction_date_cannot_be_changed_in_ui_or_post(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)
        transaction.created_at = timezone.make_aware(
            datetime(2025, 1, 2, 12, 30, 45)
        )
        transaction.is_verified = True
        transaction.save(update_fields=['created_at', 'is_verified'])
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[transaction.pk],
        )

        response = self.client.get(manage_url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="created-at-display"')
        self.assertNotContains(response, 'name="created_at"')

        response = self.client.post(
            manage_url,
            {
                'action': 'save',
                'created_at': '2025-02-03',
                'price': '12.50',
                'quantity': '1',
            },
        )

        self.assertEqual(response.status_code, 403)
        transaction.refresh_from_db()
        self.assertEqual(
            timezone.localtime(transaction.created_at),
            timezone.make_aware(datetime(2025, 1, 2, 12, 30, 45)),
        )

    def test_list_links_keep_the_current_page_when_opening_a_transaction(self):
        transaction = self.create_transaction(self.user)
        transaction.created_at = timezone.now() - timedelta(days=1)
        transaction.save(update_fields=['created_at'])
        for _ in range(5):
            self.create_transaction(self.user)

        response = self.client.get(
            reverse('transactions:transaction_list'),
            {'page': 2},
        )

        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[transaction.id])}?page=2"',
        )

    def test_manage_return_link_keeps_the_transaction_list_page(self):
        transaction = self.create_transaction(self.user)

        response = self.client.get(
            f'{reverse("transactions:transaction_manage", args=[transaction.id])}?page=2'
        )

        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_list")}?page=2"',
        )

    def test_manage_return_to_incoming_document_survives_save_and_delete(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'delete_transaction')
        document = self.create_incoming_document()
        incoming_document_url = reverse(
            'transactions:incoming_document',
            args=[document.pk],
        )
        incoming_query = f'?incoming_document={document.pk}'

        saved_transaction = self.create_transaction(self.user)
        saved_incoming_row = self.create_incoming_transaction(
            document,
            row_number=1,
        )
        saved_incoming_row.transaction = saved_transaction
        saved_incoming_row.save(update_fields=['transaction'])
        saved_manage_url = reverse(
            'transactions:transaction_manage',
            args=[saved_transaction.pk],
        )
        page = self.client.get(f'{saved_manage_url}{incoming_query}')
        self.assertEqual(
            page.context['transaction_list_url'],
            incoming_document_url,
        )

        save_response = self.client.post(
            f'{saved_manage_url}{incoming_query}',
            {'action': 'save', 'price': '20.75', 'quantity': '2'},
        )
        self.assertRedirects(
            save_response,
            incoming_document_url,
            fetch_redirect_response=False,
        )

        deleted_transaction = self.create_transaction(self.user)
        deleted_incoming_row = self.create_incoming_transaction(
            document,
            row_number=2,
        )
        deleted_incoming_row.transaction = deleted_transaction
        deleted_incoming_row.save(update_fields=['transaction'])
        delete_response = self.client.post(
            f'{reverse("transactions:transaction_manage", args=[deleted_transaction.pk])}'
            f'{incoming_query}',
            {'action': 'delete'},
        )
        self.assertRedirects(
            delete_response,
            incoming_document_url,
            fetch_redirect_response=False,
        )

    def test_toggle_verification_preserves_incoming_document_return_target(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'verify_transaction')
        document = self.create_incoming_document()
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.verified_by = self.user
        transaction.save(update_fields=['is_verified', 'verified_by'])
        incoming_row = self.create_incoming_transaction(document)
        incoming_row.transaction = transaction
        incoming_row.save(update_fields=['transaction'])
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[transaction.pk],
        )
        query = f'?incoming_document={document.pk}'

        response = self.client.post(
            f'{manage_url}{query}',
            {'action': 'toggle_verification'},
        )

        expected_manage_url = f'{manage_url}{query}'
        self.assertRedirects(
            response,
            expected_manage_url,
            fetch_redirect_response=False,
        )
        page = self.client.get(expected_manage_url)
        self.assertEqual(page.context['transaction_list_url'], reverse(
            'transactions:incoming_document',
            args=[document.pk],
        ))

    def test_edit_form_preserves_list_page_in_its_post_url(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)
        manage_url = reverse('transactions:transaction_manage', args=[transaction.id])

        response = self.client.get(f'{manage_url}?page=2')

        self.assertContains(response, f'action="{manage_url}?page=2"')

    def test_save_returns_to_the_transaction_list_page(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            f'{reverse("transactions:transaction_manage", args=[transaction.id])}?page=2',
            {'action': 'save', 'price': '20.75', 'quantity': '4'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            f'{reverse("transactions:transaction_list")}?page=2',
        )

    def test_delete_returns_to_the_transaction_list_page(self):
        self.grant_permission(self.user, 'delete_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            f'{reverse("transactions:transaction_manage", args=[transaction.id])}?page=2',
            {'action': 'delete'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            f'{reverse("transactions:transaction_list")}?page=2',
        )

    def test_manage_page_saves_transactions_without_item_price(self):
        self.grant_permission(self.user, 'change_transaction')
        self.item.price = None
        self.item.save(update_fields=['price'])
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'save', 'quantity': '4'},
        )

        self.assertRedirects(response, reverse('transactions:transaction_list'))
        transaction.refresh_from_db()
        self.assertEqual(transaction.price, Decimal('12.50'))
        self.assertEqual(transaction.quantity, 4)

    def test_manage_page_saves_zero_price_item_without_posted_quantity(self):
        self.grant_permission(self.user, 'change_transaction')
        self.item.price = Decimal('0.00')
        self.item.save(update_fields=['price'])
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'save', 'price': '20.75'},
        )

        self.assertRedirects(response, reverse('transactions:transaction_list'))
        transaction.refresh_from_db()
        self.assertEqual(transaction.price, Decimal('20.75'))
        self.assertEqual(transaction.quantity, 1)

    def test_manage_page_rejects_edit_without_change_permission(self):
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'save', 'price': '20.75', 'quantity': '4'},
        )

        self.assertEqual(response.status_code, 403)
        transaction.refresh_from_db()
        self.assertEqual(transaction.price, Decimal('12.50'))
        self.assertEqual(transaction.quantity, 1)

    def test_user_without_verify_permission_cannot_edit_verified_transaction(self):
        self.grant_permission(self.user, 'change_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.save(update_fields=['is_verified'])

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'save', 'price': '20.75', 'quantity': '4'},
        )

        self.assertEqual(response.status_code, 403)
        transaction.refresh_from_db()
        self.assertEqual(transaction.price, Decimal('12.50'))
        self.assertEqual(transaction.quantity, 1)

    def test_user_with_verify_permission_cannot_edit_verified_transaction(self):
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.save(update_fields=['is_verified'])

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'save', 'price': '20.75', 'quantity': '4'},
        )

        self.assertEqual(response.status_code, 403)
        transaction.refresh_from_db()
        self.assertEqual(transaction.price, Decimal('12.50'))
        self.assertEqual(transaction.quantity, 1)

    def test_manage_page_soft_deletes_transaction_with_delete_permission(self):
        self.grant_permission(self.user, 'delete_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'delete'},
        )

        self.assertRedirects(response, reverse('transactions:transaction_list'))
        self.assertFalse(Transaction.objects.filter(pk=transaction.pk).exists())
        self.assertTrue(
            Transaction.objects.all_with_deleted().filter(
                pk=transaction.pk,
                is_deleted=True,
            ).exists()
        )

    def test_user_without_verify_permission_cannot_delete_verified_transaction(self):
        self.grant_permission(self.user, 'delete_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.save(update_fields=['is_verified'])

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'delete'},
        )

        self.assertEqual(response.status_code, 403)
        transaction.refresh_from_db()
        self.assertFalse(transaction.is_deleted)

    def test_user_with_verify_permission_can_delete_verified_transaction(self):
        self.grant_permission(self.user, 'delete_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.save(update_fields=['is_verified'])

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'delete'},
        )

        self.assertRedirects(response, reverse('transactions:transaction_list'))
        transaction.refresh_from_db()
        self.assertTrue(transaction.is_deleted)

    def test_user_with_verify_permission_can_verify_transaction(self):
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)
        transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 12))
        transaction.save(update_fields=['created_at'])
        for minute in range(6):
            other_transaction = self.create_transaction(self.user)
            other_transaction.created_at = timezone.make_aware(
                datetime(2025, 1, 2, 13, minute)
            )
            other_transaction.save(update_fields=['created_at'])

        response = self.client.post(
            f"{reverse('transactions:transaction_manage', args=[transaction.id])}"
            "?unverified=1&date_from=2025-01-02&date_to=2025-01-03"
            "&preset=week&page=2",
            {
                'action': 'save_and_verify',
                'price': '20.75',
                'quantity': '4',
            },
        )

        self.assertRedirects(
            response,
            f"{reverse('transactions:transaction_list')}"
            "?unverified=1&date_from=2025-01-02&date_to=2025-01-03"
            "&preset=week&report_handle=cash-report&page=2",
        )
        transaction.refresh_from_db()
        self.assertTrue(transaction.is_verified)
        self.assertEqual(transaction.verified_by, self.user)
        self.assertEqual(transaction.price, Decimal('20.75'))
        self.assertEqual(transaction.quantity, 4)

    def test_verification_does_not_happen_when_transaction_changes_are_invalid(self):
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {
                'action': 'save_and_verify',
                'price': '-1.00',
                'quantity': '4',
            },
        )

        self.assertEqual(response.status_code, 400)
        transaction.refresh_from_db()
        self.assertFalse(transaction.is_verified)
        self.assertEqual(transaction.price, Decimal('12.50'))
        self.assertEqual(transaction.quantity, 1)

    def test_user_with_verify_permission_can_unverify_transaction(self):
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.verified_by = self.other_user
        transaction.created_at = timezone.make_aware(datetime(2025, 1, 2, 12))
        transaction.save(update_fields=['is_verified', 'verified_by'])

        response = self.client.post(
            f"{reverse('transactions:transaction_manage', args=[transaction.id])}"
            "?unverified=1&date_from=2025-01-02&date_to=2025-01-03"
            "&preset=week&page=1",
            {'action': 'toggle_verification'},
        )

        self.assertRedirects(
            response,
            f"{reverse('transactions:transaction_manage', args=[transaction.id])}"
            "?unverified=1&date_from=2025-01-02&date_to=2025-01-03"
            "&preset=week&report_handle=cash-report&page=1",
        )
        transaction.refresh_from_db()
        self.assertFalse(transaction.is_verified)
        self.assertIsNone(transaction.verified_by)

    def test_toggle_then_save_and_verify_keeps_plain_list_page(self):
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.verified_by = self.other_user
        transaction.save(update_fields=['is_verified', 'verified_by'])
        manage_url = reverse(
            'transactions:transaction_manage',
            args=[transaction.id],
        )

        toggle_response = self.client.post(
            f'{manage_url}?page=2',
            {'action': 'toggle_verification'},
        )

        expected_manage_url = f'{manage_url}?page=2'
        self.assertRedirects(
            toggle_response,
            expected_manage_url,
            fetch_redirect_response=False,
        )

        verify_response = self.client.post(
            expected_manage_url,
            {
                'action': 'save_and_verify',
                'price': '20.75',
                'quantity': '4',
            },
        )

        self.assertRedirects(
            verify_response,
            f'{reverse("transactions:transaction_list")}?page=2',
            fetch_redirect_response=False,
        )

    def test_user_without_verify_permission_cannot_toggle_verification(self):
        transaction = self.create_transaction(self.user)

        response = self.client.post(
            reverse('transactions:transaction_manage', args=[transaction.id]),
            {'action': 'toggle_verification'},
        )

        self.assertEqual(response.status_code, 403)
        transaction.refresh_from_db()
        self.assertFalse(transaction.is_verified)

    def test_manage_page_rejects_access_to_another_cashiers_transaction(self):
        transaction = self.create_transaction(self.other_user)

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.id])
        )

        self.assertEqual(response.status_code, 403)

    def test_manage_page_hides_actions_user_does_not_have_permission_for(self):
        transaction = self.create_transaction(self.user)

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.id])
        )

        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="action" value="delete"')
        self.assertNotContains(response, 'name="action" value="toggle_verification"')

    def test_manage_page_hides_edit_and_delete_actions_for_verified_transaction(self):
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'delete_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.save(update_fields=['is_verified'])

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.id])
        )

        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="action" value="delete"')

    def test_manage_page_shows_verified_transaction_as_read_only_to_verifier(self):
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        transaction = self.create_transaction(self.user)
        transaction.is_verified = True
        transaction.verified_by = self.user
        transaction.save(update_fields=['is_verified', 'verified_by'])

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="price"')
        self.assertContains(
            response,
            '<dt class="small fw-normal text-body-secondary mb-1">Сумма</dt>',
            html=True,
        )
        self.assertRegex(response.content.decode(), r'12[.,]50')

    def test_superuser_sees_all_transactions(self):
        superuser = get_user_model().objects.create_superuser(
            username='admin',
            password='test-password',
        )
        self.create_transaction(self.user)
        other_transaction = self.create_transaction(self.other_user)
        self.client.force_login(superuser)

        response = self.client.get(reverse('transactions:transaction_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, other_transaction.cashier.username)
        self.assertEqual(response.context['paginator'].count, 2)

    def test_transaction_list_uses_five_item_pagination(self):
        for _ in range(6):
            self.create_transaction(self.user)

        response = self.client.get(reverse('transactions:transaction_list'))

        self.assertEqual(response.context['page_obj'].paginator.per_page, 5)
        self.assertEqual(response.context['page_obj'].object_list.count(), 5)
        self.assertContains(response, 'page=2')

    def test_item_type_button_leads_to_creation_form_for_its_type(self):
        response = self.client.get(reverse('transactions:item_type_select'))

        self.assertContains(response, self.item_type.name)
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_create", args=[self.item_type.id])}"',
        )

        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'<p class="text-secondary text-uppercase small fw-light mb-0">{self.item.name}</p>',
            html=True,
        )
        self.assertContains(response, f'type="hidden" name="item" value="{self.item.id}"')
        self.assertNotContains(response, 'name="incoming_transaction"')
        self.assertNotContains(response, 'создаётся на основе входящего документа')
        self.assertNotContains(response, '<select name="item"')
        self.assertNotContains(response, reverse('transactions:product_search'))

    def test_open_list_type_opens_name_and_price_form_even_without_active_items(self):
        self.item_type.is_open_list = True
        self.item_type.save(update_fields=['is_open_list'])
        self.item.is_active = False
        self.item.save(update_fields=['is_active'])

        response = self.client.get(reverse('transactions:item_type_select'))

        open_list_url = reverse(
            'transactions:new_open_list_item',
            args=[self.item_type.id],
        )
        self.assertContains(response, f'href="{open_list_url}"')
        self.assertNotContains(response, 'disabled')

        response = self.client.get(open_list_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="name"')
        self.assertContains(response, 'name="price"')
        self.assertNotContains(response, 'name="quantity"')
        self.assertNotContains(response, 'name="keep_active"')

    def test_open_list_form_creates_item_and_transaction(self):
        self.item_type.is_open_list = True
        self.item_type.save(update_fields=['is_open_list'])
        self.grant_permission(self.user, 'verify_transaction')

        response = self.client.post(
            reverse('transactions:new_open_list_item', args=[self.item_type.id]),
            {'name': 'Разовая треба', 'price': '7.50'},
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        item = Item.objects.get(item_type=self.item_type, name='Разовая треба')
        self.assertEqual(item.price, Decimal('7.50'))
        transaction = Transaction.objects.get(item=item)
        self.assertEqual(transaction.cashier, self.user)
        self.assertEqual(transaction.price, Decimal('7.50'))
        self.assertEqual(transaction.quantity, 1)
        self.assertTrue(transaction.is_verified)
        self.assertEqual(transaction.verified_by, self.user)

    def test_open_list_form_reuses_existing_item_and_updates_its_price(self):
        self.item_type.is_open_list = True
        self.item_type.save(update_fields=['is_open_list'])
        item_count = Item.objects.filter(item_type=self.item_type).count()

        response = self.client.post(
            reverse('transactions:new_open_list_item', args=[self.item_type.id]),
            {'name': self.item.name.upper(), 'price': '15.00'},
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        self.assertEqual(Item.objects.filter(item_type=self.item_type).count(), item_count)
        self.item.refresh_from_db()
        self.assertEqual(self.item.price, Decimal('15.00'))
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.item, self.item)
        self.assertEqual(transaction.price, Decimal('15.00'))

    def test_open_list_form_restores_inactive_item_and_updates_its_price(self):
        self.item_type.is_open_list = True
        self.item_type.save(update_fields=['is_open_list'])
        self.item.is_active = False
        self.item.save(update_fields=['is_active'])
        item_count = Item.objects.filter(item_type=self.item_type).count()

        response = self.client.post(
            reverse('transactions:new_open_list_item', args=[self.item_type.id]),
            {'name': self.item.name.upper(), 'price': '15.00'},
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        self.assertEqual(Item.objects.filter(item_type=self.item_type).count(), item_count)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_active)
        self.assertEqual(self.item.price, Decimal('15.00'))
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.item, self.item)
        self.assertEqual(transaction.price, Decimal('15.00'))

    def test_open_list_suggestions_include_all_active_unique_names_for_same_type(self):
        self.item_type.is_open_list = True
        self.item_type.save(update_fields=['is_open_list'])
        base_time = timezone.now() - timedelta(days=1)
        items = [
            Item.objects.create(
                item_type=self.item_type,
                name=f'Позиция {index}',
                handle=f'open-list-item-{index}',
                price=Decimal('1.00'),
                order_number=index + 1,
            )
            for index in range(32)
        ]
        for index, item in enumerate(items):
            Transaction.objects.create(
                item=item,
                price=Decimal('1.00'),
                cashier=self.user,
                created_at=base_time + timedelta(minutes=index),
            )
        Transaction.objects.create(
            item=items[31],
            price=Decimal('1.00'),
            cashier=self.user,
            created_at=base_time + timedelta(minutes=33),
        )
        inactive_item = Item.objects.create(
            item_type=self.item_type,
            name='Неактивная позиция',
            handle='inactive-open-list-item',
            price=Decimal('9.00'),
            is_active=False,
        )
        Transaction.objects.create(
            item=inactive_item,
            price=Decimal('9.00'),
            cashier=self.user,
            created_at=base_time + timedelta(days=2),
        )
        other_type = ItemType.objects.create(
            name='Другая открытая категория',
            handle='another-open-list',
            is_open_list=True,
            order_number=2,
        )
        other_item = Item.objects.create(
            item_type=other_type,
            name='Не показывать',
            handle='not-suggested',
            price=Decimal('1.00'),
        )
        Transaction.objects.create(
            item=other_item,
            price=Decimal('1.00'),
            cashier=self.user,
            created_at=base_time + timedelta(days=1),
        )

        response = self.client.get(
            reverse('transactions:new_open_list_item', args=[self.item_type.id])
        )

        suggestions = list(response.context['recent_item_names'])
        self.assertEqual(len(suggestions), 33)
        self.assertEqual(suggestions[0], 'Позиция 31')
        self.assertEqual(suggestions[-1], self.item.name)
        self.assertNotIn('Не показывать', suggestions)
        self.assertNotIn('Неактивная позиция', suggestions)
        self.assertEqual(suggestions.count('Позиция 31'), 1)
        expected_item_prices = {
            f'позиция {index}': '1.00'
            for index in range(31, -1, -1)
        }
        expected_item_prices[self.item.name.casefold()] = str(self.item.price)
        self.assertEqual(response.context['item_prices'], expected_item_prices)
        self.assertContains(response, '<datalist id="recent-item-names"></datalist>')
        self.assertContains(response, 'id="active-item-names"')
        self.assertNotContains(response, '<option value="Позиция 31">')
        self.assertNotContains(response, 'Неактивная позиция')

    def test_multiple_items_show_item_dropdown_and_item_type_name(self):
        additional_item = Item.objects.create(
            item_type=self.item_type,
            name='Дополнительная позиция',
            handle='additional-item',
            price=Decimal('8.00'),
            order_number=2,
        )

        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )

        self.assertContains(
            response,
            f'<p class="text-secondary text-uppercase small fw-light mb-0">{self.item_type.name}</p>',
            html=True,
        )
        self.assertContains(response, '<select name="item"')
        self.assertContains(response, f'>{self.item.name}</option>')
        self.assertContains(response, f'>{additional_item.name}</option>')
        self.assertNotContains(response, 'type="hidden" name="item"')

    def test_bank_receipt_transaction_date_is_displayed_and_saved(self):
        bank_receipt = Item.objects.get(handle='bank-receipt')

        response = self.client.get(
            reverse(
                'transactions:transaction_create',
                args=[bank_receipt.item_type_id],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="created-at-field-container" hidden')
        self.assertContains(response, '["bank-receipt"]')
        self.assertContains(response, f'"{bank_receipt.pk}": "bank-receipt"')
        self.assertContains(response, 'type="datetime-local"')
        self.assertContains(response, 'lang="ru"')
        self.assertContains(response, 'name="created_at"')
        initial_created_at = timezone.make_aware(
            response.context['form']['created_at'].value()
        )
        self.assertContains(
            response,
            f'value="{initial_created_at.strftime("%Y-%m-%dT%H:%M")}"',
        )
        current_time = timezone.localtime()
        self.assertLess(
            abs((initial_created_at - current_time).total_seconds()),
            60,
        )

        response = self.client.post(
            reverse(
                'transactions:transaction_create',
                args=[bank_receipt.item_type_id],
            ),
            {
                'item': bank_receipt.pk,
                'price': '5.00',
                'quantity': '1',
                'created_at': '2026-10-31T14:37',
            },
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        transaction = Transaction.objects.get(item=bank_receipt)
        self.assertEqual(timezone.localtime(transaction.created_at).year, 2026)
        self.assertEqual(timezone.localtime(transaction.created_at).month, 10)
        self.assertEqual(timezone.localtime(transaction.created_at).day, 31)
        self.assertEqual(timezone.localtime(transaction.created_at).hour, 14)
        self.assertEqual(timezone.localtime(transaction.created_at).minute, 37)

    def test_transaction_date_is_not_saved_for_other_item_handles(self):
        response = self.client.post(
            reverse('transactions:transaction_create', args=[self.item_type.id]),
            {
                'item': self.item.pk,
                'price': '',
                'quantity': '1',
                'created_at': '2026-10-31T14:37',
            },
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        transaction = Transaction.objects.get(item=self.item)
        self.assertNotEqual(
            timezone.localtime(transaction.created_at).date(),
            datetime(2026, 10, 31).date(),
        )

    def test_products_button_opens_product_group_types(self):
        product_group = ItemType.objects.create(
            name='Тестовая группа товаров',
            handle='test-product-group',
            order_number=2,
            is_product_group=True,
        )
        Item.objects.create(
            item_type=product_group,
            name='Позиция группы',
            handle='product-group-item',
            price=Decimal('5.00'),
            order_number=1,
        )
        response = self.client.get(reverse('transactions:item_type_select'))

        self.assertContains(
            response,
            f'href="{reverse("transactions:product_group_select")}"',
        )
        self.assertContains(
            response,
            f'href="{reverse("transactions:product_search")}"',
        )
        self.assertContains(response, 'Товары')
        self.assertNotContains(response, product_group.name)

        response = self.client.get(reverse('transactions:product_group_select'))

        self.assertContains(response, product_group.name)
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_create", args=[product_group.id])}"',
        )
        self.assertNotContains(response, f'href="{reverse("transactions:product_group_select")}"')
        self.assertNotContains(response, self.item_type.name)

    def test_product_search_lists_only_active_product_group_items_and_selects_item(self):
        product_group = ItemType.objects.create(
            name='Товары для поиска',
            handle='searchable-products',
            is_product_group=True,
        )
        item = Item.objects.create(
            item_type=product_group,
            name='Икона для поиска',
            handle='searchable-icon',
            price=Decimal('80.00'),
        )
        Item.objects.create(
            item_type=product_group,
            name='Другая икона',
            handle='other-searchable-icon',
            price=Decimal('45.00'),
        )
        inactive_item = Item.objects.create(
            item_type=product_group,
            name='Неактивный товар',
            handle='inactive-search-product',
            is_active=False,
        )

        response = self.client.get(reverse('transactions:product_search'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, item.name)
        self.assertNotContains(response, inactive_item.name)
        self.assertNotContains(response, self.item.name)

        response = self.client.get(
            reverse('transactions:product_search'),
            {'item': item.pk},
        )

        self.assertContains(response, product_group.name)
        self.assertContains(response, item.name)
        self.assertContains(response, '80.00 руб.')
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_create", args=[product_group.pk])}?item={item.pk}"',
        )

        response = self.client.get(
            reverse('transactions:transaction_create', args=[product_group.pk]),
            {'item': item.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{item.pk}" selected')
        self.assertContains(
            response,
            f'href="{reverse("transactions:product_search")}?item={item.pk}"',
        )

    def test_product_search_cannot_select_inactive_or_non_product_items(self):
        product_group = ItemType.objects.create(
            name='Группа для проверки',
            handle='product-group-check',
            is_product_group=True,
        )
        inactive_item = Item.objects.create(
            item_type=product_group,
            name='Неактивный товар для проверки',
            handle='inactive-product-check',
            is_active=False,
        )

        response = self.client.get(
            reverse('transactions:product_search'),
            {'item': inactive_item.pk},
        )

        self.assertRedirects(response, reverse('welcome_landing'))

        response = self.client.get(
            reverse('transactions:product_search'),
            {'item': self.item.pk},
        )

        self.assertRedirects(response, reverse('welcome_landing'))

        active_product = Item.objects.create(
            item_type=product_group,
            name='Активный товар из другой категории',
            handle='active-product-other-category',
        )
        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.pk]),
            {'item': active_product.pk},
        )

        self.assertRedirects(response, reverse('welcome_landing'))

    def test_product_group_page_has_new_product_button_after_item_types(self):
        response = self.client.get(reverse('transactions:product_group_select'))

        self.assertNotContains(response, 'Новый товар')

        self.grant_directory_permission(self.user, 'add_item')
        response = self.client.get(reverse('transactions:product_group_select'))

        self.assertContains(
            response,
            f'href="{reverse("transactions:new_product_transaction")}"',
        )
        self.assertContains(response, 'Новый товар')

    def test_new_product_requires_directory_add_item_permission(self):
        create_url = reverse('transactions:new_product_transaction')

        response = self.client.get(create_url)
        self.assertEqual(response.status_code, 403)

        response = self.client.post(
            create_url,
            {
                'name': 'Недоступный товар',
                'price': '25.50',
                'quantity': '1',
                'keep_active': 'on',
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Item.objects.filter(name='Недоступный товар').exists())
        self.assertFalse(Transaction.objects.exists())

    def test_new_product_creates_item_in_others_and_transaction(self):
        self.grant_directory_permission(self.user, 'add_item')
        self.grant_permission(self.user, 'verify_transaction')
        create_url = reverse('transactions:new_product_transaction')

        response = self.client.post(
            create_url,
            {
                'name': 'Новая книга',
                'price': '25.50',
                'quantity': '2',
                'keep_active': 'on',
            },
        )

        self.assertRedirects(response, reverse('transactions:product_group_select'))
        item_type = ItemType.objects.get(handle='product-other')
        self.assertTrue(item_type.is_product_group)
        item = Item.objects.get(name='Новая книга')
        self.assertEqual(item.item_type, item_type)
        self.assertTrue(item.is_active)
        transaction = Transaction.objects.get(item=item)
        self.assertEqual(transaction.cashier, self.user)
        self.assertEqual(transaction.price, Decimal('25.50'))
        self.assertEqual(transaction.quantity, 2)
        self.assertTrue(transaction.is_verified)
        self.assertEqual(transaction.verified_by, self.user)

    def test_new_product_suggestions_filter_and_sort_active_product_group_items(self):
        self.grant_directory_permission(self.user, 'add_item')
        product_group_one = ItemType.objects.create(
            name='Product group one',
            handle='product-group-one-for-suggestions',
            is_product_group=True,
            order_number=2,
        )
        product_group_two = ItemType.objects.create(
            name='Product group two',
            handle='product-group-two-for-suggestions',
            is_product_group=True,
            order_number=3,
        )
        base_time = timezone.now().replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        products = {
            name: Item.objects.create(
                item_type=item_type,
                name=name,
                handle=handle,
                price=price,
                is_active=is_active,
            )
            for name, item_type, handle, price, is_active in (
                (
                    'Beta product',
                    product_group_one,
                    'beta-product-suggestion',
                    Decimal('2.00'),
                    True,
                ),
                (
                    'Alpha product',
                    product_group_two,
                    'alpha-product-suggestion',
                    Decimal('3.00'),
                    True,
                ),
                (
                    'Zulu recent product',
                    product_group_one,
                    'zulu-product-suggestion',
                    Decimal('4.00'),
                    True,
                ),
                (
                    'Zero price product',
                    product_group_one,
                    'zero-price-product-suggestion',
                    Decimal('0.00'),
                    True,
                ),
                (
                    'Inactive product',
                    product_group_one,
                    'inactive-product-suggestion',
                    Decimal('5.00'),
                    False,
                ),
                (
                    'Not a product group item',
                    self.item_type,
                    'non-group-product-suggestion',
                    Decimal('6.00'),
                    True,
                ),
            )
        }
        transaction_times = {
            'Alpha product': base_time + timedelta(hours=2),
            'Beta product': base_time + timedelta(hours=10),
            'Zulu recent product': base_time + timedelta(days=1),
            'Inactive product': base_time + timedelta(days=2),
            'Not a product group item': base_time + timedelta(days=3),
        }
        for name, created_at in transaction_times.items():
            Transaction.objects.create(
                item=products[name],
                price=products[name].price,
                cashier=self.user,
                created_at=created_at,
            )

        response = self.client.get(reverse('transactions:new_product_transaction'))

        self.assertEqual(
            response.context['product_names'],
            [
                'Zulu recent product',
                'Alpha product',
                'Beta product',
                'Zero price product',
            ],
        )
        self.assertEqual(
            response.context['product_prices'],
            {
                'zulu recent product': '4.00',
                'alpha product': '3.00',
                'beta product': '2.00',
            },
        )
        self.assertContains(response, '<datalist id="recent-product-names">')
        self.assertContains(response, 'list="recent-product-names"')
        self.assertNotContains(response, 'Inactive product')
        self.assertNotContains(response, 'Not a product group item')

    def test_new_product_suggestions_include_all_products_without_backend_limit(self):
        self.grant_directory_permission(self.user, 'add_item')
        product_group = ItemType.objects.create(
            name='Large product group',
            handle='large-product-group-for-suggestions',
            is_product_group=True,
            order_number=2,
        )
        for index in range(35):
            Item.objects.create(
                item_type=product_group,
                name=f'Product {index:02}',
                handle=f'product-suggestion-{index:02}',
                price=Decimal('1.00'),
            )

        response = self.client.get(reverse('transactions:new_product_transaction'))

        product_names = response.context['product_names']
        self.assertEqual(len(product_names), 35)
        self.assertEqual(product_names[0], 'Product 00')
        self.assertEqual(product_names[-1], 'Product 34')
        self.assertContains(response, '<datalist id="recent-product-names"></datalist>')
        self.assertContains(response, 'id="product-names-data"')
        self.assertNotContains(response, '<option value="Product 00">')

    def test_new_product_can_be_created_inactive(self):
        self.grant_directory_permission(self.user, 'add_item')
        self.client.post(
            reverse('transactions:new_product_transaction'),
            {
                'name': 'Разовый товар',
                'price': '8.00',
                'quantity': '1',
            },
        )

        item = Item.objects.get(name='Разовый товар')
        self.assertFalse(item.is_active)
        self.assertTrue(Transaction.objects.filter(item=item).exists())

    def test_existing_item_name_is_reused_without_creating_duplicate(self):
        self.grant_directory_permission(self.user, 'add_item')
        existing_item = Item.objects.create(
            item_type=self.item_type,
            name='Уже в справочнике',
            handle='already-in-directory',
            price=Decimal('3.00'),
            order_number=2,
        )
        item_count = Item.objects.count()

        response = self.client.post(
            reverse('transactions:new_product_transaction'),
            {
                'name': 'уже в справочнике',
                'price': '4.50',
                'quantity': '3',
                'keep_active': 'on',
            },
        )

        self.assertRedirects(response, reverse('transactions:product_group_select'))
        self.assertEqual(Item.objects.count(), item_count)
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.item, existing_item)
        self.assertEqual(transaction.price, Decimal('4.50'))
        self.assertEqual(transaction.quantity, 3)
        existing_item.refresh_from_db()
        self.assertEqual(existing_item.price, Decimal('3.00'))
        self.assertFalse(ItemType.objects.filter(name='Others').exists())

    def test_new_product_reactivates_existing_item_without_updating_its_price(self):
        self.grant_directory_permission(self.user, 'add_item')
        inactive_item = Item.objects.create(
            item_type=self.item_type,
            name='Неактивный товар из справочника',
            handle='inactive-product-for-new-transaction',
            price=Decimal('3.00'),
            is_active=False,
        )

        response = self.client.post(
            reverse('transactions:new_product_transaction'),
            {
                'name': inactive_item.name.upper(),
                'price': '4.50',
                'quantity': '2',
                'keep_active': 'on',
            },
        )

        self.assertRedirects(response, reverse('transactions:product_group_select'))
        inactive_item.refresh_from_db()
        self.assertTrue(inactive_item.is_active)
        self.assertEqual(inactive_item.price, Decimal('3.00'))
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.item, inactive_item)
        self.assertEqual(transaction.price, Decimal('4.50'))
        self.assertEqual(transaction.quantity, 2)

    def test_item_type_without_active_items_has_disabled_button(self):
        inactive_type = ItemType.objects.create(
            name='Пустая категория',
            handle='empty-category',
            order_number=2,
        )
        response = self.client.get(reverse('transactions:item_type_select'))

        self.assertContains(
            response,
            f'<button type="button" class="btn w-100 h-100 py-3 d-flex align-items-center justify-content-center fs-5 btn-outline-secondary" disabled>{inactive_type.name}</button>',
            html=True,
        )
        self.assertNotContains(
            response,
            f'href="{reverse("transactions:transaction_create", args=[inactive_type.id])}"',
        )

    def test_item_type_with_only_inactive_items_has_disabled_button(self):
        inactive_type = ItemType.objects.create(
            name='Категория без активных позиций',
            handle='inactive-category',
            order_number=2,
        )
        Item.objects.create(
            item_type=inactive_type,
            name='Неактивная позиция',
            handle='inactive-item',
            price=Decimal('1.00'),
            order_number=1,
            is_active=False,
        )

        response = self.client.get(reverse('transactions:item_type_select'))

        self.assertNotContains(
            response,
            f'href="{reverse("transactions:transaction_create", args=[inactive_type.id])}"',
        )

    def test_create_transaction_assigns_current_cashier(self):
        response = self.client.post(
            reverse('transactions:transaction_create', args=[self.item_type.id]),
            {
                'item': self.item.id,
                'price': '12.50',
                'quantity': 3,
            },
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.cashier, self.user)
        self.assertEqual(transaction.item, self.item)
        self.assertEqual(transaction.total_cost, Decimal('37.50'))

    def test_transaction_total_cost_preserves_zero_price_decimal(self):
        transaction = self.create_transaction(self.user)
        transaction.price = Decimal('0.00')
        transaction.quantity = 3

        self.assertEqual(transaction.total_cost, Decimal('0.00'))
        self.assertIsInstance(transaction.total_cost, Decimal)

    def test_inactive_items_cannot_be_selected_for_new_transactions(self):
        self.item.is_active = False
        self.item.save(update_fields=['is_active'])

        response = self.client.post(
            reverse('transactions:transaction_create', args=[self.item_type.id]),
            {
                'item': self.item.id,
                'price': '12.50',
                'quantity': 1,
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Transaction.objects.exists())

    def test_item_without_price_hides_field_and_saves_zero(self):
        self.item.price = None
        self.item.save(update_fields=['price'])

        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )
        self.assertContains(response, '"%s": null' % self.item.id)
        self.assertContains(response, 'id="price-field-container"')

        response = self.client.post(
            reverse('transactions:transaction_create', args=[self.item_type.id]),
            {'item': self.item.id, 'quantity': 1},
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.price, Decimal('0.00'))

    def test_quantity_is_hidden_until_item_is_selected(self):
        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )

        self.assertContains(response, 'id="quantity-field-container" hidden')
        self.assertContains(
            response,
            'quantityContainer.hidden = !hasSelectedItem || (hasItemPrice && Number(itemPrice) === 0);',
        )

    def test_create_button_is_shown_only_when_an_item_is_selected(self):
        Item.objects.create(
            item_type=self.item_type,
            name='Дополнительная позиция',
            handle='additional-item-for-selection',
            price=Decimal('15.00'),
            order_number=2,
        )
        create_url = reverse(
            'transactions:transaction_create',
            args=[self.item_type.id],
        )

        response = self.client.get(create_url)
        self.assertContains(
            response,
            'id="create-transaction-button" class="btn btn-primary w-100 py-2 text-uppercase" hidden',
        )

        response = self.client.get(create_url, {'item': self.item.id})
        self.assertContains(
            response,
            'createTransactionButton.hidden = !hasSelectedItem;',
        )
        self.assertContains(response, f'value="{self.item.id}" selected')

    def test_zero_price_item_hides_quantity_field(self):
        self.item.price = Decimal('0.00')
        self.item.save(update_fields=['price'])

        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )

        self.assertContains(
            response,
            'quantityContainer.hidden = !hasSelectedItem || (hasItemPrice && Number(itemPrice) === 0);',
        )

    def test_item_without_price_shows_quantity(self):
        self.item.price = None
        self.item.save(update_fields=['price'])

        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )

        self.assertContains(
            response,
            'quantityContainer.hidden = !hasSelectedItem || (hasItemPrice && Number(itemPrice) === 0);',
        )

    def test_fixed_item_price_is_used_even_if_posted_price_is_tampered(self):
        response = self.client.post(
            reverse('transactions:transaction_create', args=[self.item_type.id]),
            {
                'item': self.item.id,
                'price': '0.01',
                'quantity': 1,
            },
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        self.assertEqual(Transaction.objects.get().price, Decimal('12.50'))

    def test_fixed_item_price_is_displayed_as_text(self):
        response = self.client.get(
            reverse('transactions:transaction_create', args=[self.item_type.id])
        )

        self.assertContains(response, 'id="price-display"')
        self.assertContains(response, 'priceInput.hidden = true;')
        self.assertContains(
            response,
            'priceDisplay.textContent = `${itemPrice} ₽`;',
        )

    def test_zero_price_item_requires_a_custom_price_greater_than_zero(self):
        self.item.price = Decimal('0.00')
        self.item.save(update_fields=['price'])
        create_url = reverse(
            'transactions:transaction_create',
            args=[self.item_type.id],
        )

        for submitted_price in ('', '0', '0.00'):
            with self.subTest(price=submitted_price):
                response = self.client.post(
                    create_url,
                    {
                        'item': self.item.id,
                        'price': submitted_price,
                        'quantity': 1,
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Transaction.objects.exists())

        response = self.client.post(
            create_url,
            {
                'item': self.item.id,
                'price': '0.01',
                'quantity': 1,
            },
        )

        self.assertRedirects(response, reverse('transactions:item_type_select'))
        self.assertEqual(Transaction.objects.get().price, Decimal('0.01'))

    def test_incoming_documents_list_only_shows_documents_with_pending_active_rows(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        pending_document = self.create_incoming_document()
        pending_row = self.create_incoming_transaction(
            pending_document,
            report_date=timezone.localdate(pending_document.created_at),
        )
        processed_document = IncomingDocument.objects.create(
            document_type=DocumentType.CANDLE_REPORT,
            dropbox_file_id='processed-test-file',
            original_name='Обработано.xlsx',
            dropbox_path='/reports/Обработано.xlsx',
            local_file='dropbox/Обработано.xlsx',
        )
        processed_row = self.create_incoming_transaction(processed_document)
        processed_row.transaction = self.create_transaction(self.user)
        processed_row.save(update_fields=['transaction'])
        deleted_document = IncomingDocument.objects.create(
            document_type=DocumentType.PRODUCT_REPORT,
            dropbox_file_id='deleted-test-file',
            original_name='Удалено.xlsx',
            dropbox_path='/reports/Удалено.xlsx',
            local_file='dropbox/Удалено.xlsx',
        )
        self.create_incoming_transaction(deleted_document).delete_soft()

        response = self.client.get(reverse('transactions:incoming_documents'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, pending_document.original_name)
        self.assertNotContains(response, processed_document.original_name)
        self.assertNotContains(response, deleted_document.original_name)
        self.assertEqual(response.context['documents'][0].incoming_pending_count, 1)
        self.assertEqual(
            response.context['documents'][0].incoming_manual_review_count,
            0,
        )
        self.assertIsNone(pending_row.transaction_id)

    def test_incoming_documents_list_uses_archive_style_and_conflict_badge(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        self.create_incoming_transaction(
            document,
            raw_counts=[1],
            quantity=2,
        )

        response = self.client.get(reverse('transactions:incoming_documents'))

        self.assertContains(
            response,
            f'href="{reverse("transactions:incoming_document", args=[document.pk])}" '
            'class="link-body-emphasis text-decoration-none"',
        )
        self.assertContains(
            response,
            '<span class="badge bg-warning-subtle text-warning-emphasis fw-medium">',
        )
        self.assertContains(response, 'bi-box-seam text-success')
        self.assertContains(response, 'text-body-secondary mb-1 fs-6 fw-light')
        self.assertNotContains(response, 'class="card')
        self.assertNotContains(response, 'Открыть')

    def test_incoming_document_bulk_add_creates_only_matched_rows_and_links_them(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'add_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        document = self.create_incoming_document()
        matched = self.create_incoming_transaction(
            document,
            raw_counts=[1, 2],
            quantity=3,
            row_number=1,
            report_date=timezone.localdate(document.created_at),
        )
        needs_review = self.create_incoming_transaction(
            document,
            item=None,
            use_default_item=False,
            raw_counts=[1],
            row_number=2,
        )
        self.assertTrue(matched.is_matched)
        self.assertFalse(needs_review.is_matched)
        url = reverse('transactions:incoming_document', args=[document.pk])

        response = self.client.post(url, {'action': 'add_matched'})

        self.assertRedirects(response, url)
        matched.refresh_from_db()
        needs_review.refresh_from_db()
        created = matched.transaction
        self.assertIsNotNone(created)
        self.assertEqual(created.item, self.item)
        self.assertEqual(created.price, Decimal('12.50'))
        self.assertEqual(created.quantity, 3)
        self.assertEqual(created.cashier, self.user)
        self.assertTrue(created.is_verified)
        self.assertEqual(created.verified_by, self.user)
        self.assertEqual(matched.processed_by, self.user)
        self.assertIsNone(needs_review.transaction_id)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_incoming_document_bulk_add_redirects_when_no_pending_rows_remain(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'add_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            report_date=timezone.localdate(document.created_at),
        )

        response = self.client.post(
            reverse('transactions:incoming_document', args=[document.pk]),
            {'action': 'add_matched'},
        )

        self.assertRedirects(response, reverse('transactions:incoming_documents'))
        incoming.refresh_from_db()
        self.assertIsNotNone(incoming.transaction_id)

    def test_incoming_document_lists_pending_and_processed_rows(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        pending = self.create_incoming_transaction(
            document,
            row_number=1,
            report_date=timezone.localdate(document.created_at),
        )
        processed = self.create_incoming_transaction(
            document,
            row_number=2,
        )
        transaction = self.create_transaction(self.user)
        processed.transaction = transaction
        processed.save(update_fields=['transaction'])
        url = reverse('transactions:incoming_document', args=[document.pk])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="{reverse("transactions:incoming_transaction_detail", args=[pending.pk])}"',
        )
        self.assertContains(
            response,
            f'href="{reverse("transactions:transaction_manage", args=[transaction.pk])}'
            f'?incoming_document={document.pk}"',
        )
        self.assertRegex(
            response.content.decode(),
            r'<i class="bi bi-check-circle-fill text-primary[^"]*" title="Транзакция создана"',
        )
        self.assertRegex(
            response.content.decode(),
            r'text-body-(?:secondary|tertiary)',
        )
        self.assertEqual(len(response.context['incoming_rows']), 2)
        self.assertEqual(response.context['pending_rows_count'], 1)
        self.assertEqual(response.context['matched_rows_count'], 1)

    def test_incoming_document_marks_soft_deleted_related_transaction(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        transaction = self.create_transaction(self.user)
        incoming.transaction = transaction
        incoming.save(update_fields=['transaction'])
        transaction.delete_soft()

        response = self.client.get(
            reverse('transactions:incoming_document', args=[document.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<i class="bi bi-x-circle-fill text-danger fs-6 ms-2" '
            'title="Связанная транзакция удалена"',
        )
        self.assertTrue(response.context['incoming_rows'][0].is_transaction_deleted)

    def test_incoming_transaction_str_uses_fallback_for_empty_raw_name(self):
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            item=None,
            use_default_item=False,
            raw_name='',
        )

        self.assertIn('[Не найден: без названия]', str(incoming))

    def test_deleted_transaction_requires_incoming_document_context_to_view(self):
        transaction = self.create_transaction(self.user)
        transaction.delete_soft()

        response = self.client.get(
            reverse('transactions:transaction_manage', args=[transaction.pk])
        )

        self.assertEqual(response.status_code, 404, response.get('Location'))

    def test_deleted_transaction_context_requires_incoming_review_permission(self):
        document = self.create_incoming_document()
        transaction = self.create_transaction(self.user)
        transaction.delete_soft()

        response = self.client.get(
            f'{reverse("transactions:transaction_manage", args=[transaction.pk])}'
            f'?incoming_document={document.pk}'
        )

        self.assertEqual(response.status_code, 404)

    def test_deleted_transaction_is_read_only_when_opened_from_incoming_document(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_transaction')
        self.grant_permission(self.user, 'delete_transaction')
        self.grant_permission(self.user, 'verify_transaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        transaction = self.create_transaction(self.user)
        incoming.transaction = transaction
        incoming.save(update_fields=['transaction'])
        transaction.delete_soft()
        incoming_document_url = reverse(
            'transactions:incoming_document',
            args=[document.pk],
        )
        manage_url = (
            f'{reverse("transactions:transaction_manage", args=[transaction.pk])}'
            f'?incoming_document={document.pk}'
        )

        response = self.client.get(manage_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Удалена')
        self.assertContains(response, f'href="{incoming_document_url}"')
        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="action" value="save_and_verify"')
        self.assertNotContains(response, 'name="action" value="toggle_verification"')
        self.assertNotContains(response, 'name="action" value="delete"')
        self.assertEqual(response.context['transaction_list_url'], incoming_document_url)

        post_response = self.client.post(
            manage_url,
            {'action': 'delete'},
        )
        self.assertEqual(post_response.status_code, 403)

    def test_incoming_document_delete_all_soft_deletes_only_unprocessed_rows(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'delete_incomingtransaction')
        document = self.create_incoming_document()
        pending = self.create_incoming_transaction(document, row_number=1)
        processed = self.create_incoming_transaction(document, row_number=2)
        processed.transaction = self.create_transaction(self.user)
        processed.save(update_fields=['transaction'])
        url = reverse('transactions:incoming_document', args=[document.pk])

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="action" value="delete_all"')
        self.assertNotContains(page, '<table')

        response = self.client.post(url, {'action': 'delete_all'})

        self.assertRedirects(response, reverse('transactions:incoming_documents'))
        self.assertFalse(IncomingTransaction.objects.filter(pk=pending.pk).exists())
        self.assertTrue(
            IncomingTransaction.objects.all_with_deleted().filter(
                pk=pending.pk,
                is_deleted=True,
            ).exists()
        )
        self.assertTrue(IncomingTransaction.objects.filter(pk=processed.pk).exists())
        processed.refresh_from_db()
        self.assertIsNotNone(processed.transaction_id)
        self.assertTrue(
            any(
                'Содержимое документа удалено' in str(message)
                for message in response.wsgi_request._messages
            )
        )

    def test_incoming_document_delete_all_requires_delete_permission(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)

        response = self.client.post(
            reverse('transactions:incoming_document', args=[document.pk]),
            {'action': 'delete_all'},
        )

        self.assertEqual(response.status_code, 403)
        incoming.refresh_from_db()
        self.assertFalse(incoming.is_deleted)

    def test_incoming_document_add_matched_requires_add_transaction_permission(self):
        reviewer = get_user_model().objects.create_user(
            username='reviewer-without-add-permission',
            password='test-password',
        )
        self.grant_permission(reviewer, 'view_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            report_date=timezone.localdate(document.created_at),
        )
        self.client.force_login(reviewer)

        response = self.client.post(
            reverse('transactions:incoming_document', args=[document.pk]),
            {'action': 'add_matched'},
        )

        self.assertEqual(response.status_code, 403)
        incoming.refresh_from_db()
        self.assertIsNone(incoming.transaction_id)

    def test_report_date_form_and_update_require_change_permission(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        url = reverse('transactions:incoming_document', args=[document.pk])

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="action" value="update_report_date"')

        response = self.client.post(
            url,
            {
                'action': 'update_report_date',
                'report_date': '2025-03-04',
            },
        )

        self.assertEqual(response.status_code, 403)
        incoming.refresh_from_db()
        self.assertIsNone(incoming.report_date)

    def test_report_date_form_is_hidden_when_document_has_no_pending_rows(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        document = self.create_incoming_document()
        processed = self.create_incoming_transaction(document)
        processed.transaction = self.create_transaction(self.user)
        processed.save(update_fields=['transaction'])

        response = self.client.get(
            reverse('transactions:incoming_document', args=[document.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['pending_rows_count'], 0)
        self.assertNotContains(response, 'name="action" value="update_report_date"')

    def test_bulk_report_date_update_only_changes_pending_rows_in_document(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        document = self.create_incoming_document()
        report_date = timezone.localdate(document.created_at)
        pending = self.create_incoming_transaction(
            document,
            report_date=date(2024, 1, 1),
            row_number=1,
        )
        processed = self.create_incoming_transaction(
            document,
            report_date=date(2024, 1, 2),
            row_number=2,
        )
        processed.transaction = self.create_transaction(self.user)
        processed.save(update_fields=['transaction'])
        other_document = IncomingDocument.objects.create(
            document_type=DocumentType.PRODUCT_REPORT,
            dropbox_file_id='other-incoming-test-file',
            original_name='Другая ведомость.xlsx',
            dropbox_path='/reports/Другая ведомость.xlsx',
            local_file='dropbox/Другая ведомость.xlsx',
        )
        other_pending = self.create_incoming_transaction(
            other_document,
            report_date=date(2024, 1, 3),
        )
        url = reverse('transactions:incoming_document', args=[document.pk])

        response = self.client.post(
            url,
            {
                'action': 'update_report_date',
                'report_date': report_date.isoformat(),
            },
        )

        self.assertRedirects(response, url)
        pending.refresh_from_db()
        processed.refresh_from_db()
        other_pending.refresh_from_db()
        self.assertEqual(pending.report_date, report_date)
        self.assertEqual(processed.report_date, date(2024, 1, 2))
        self.assertEqual(other_pending.report_date, date(2024, 1, 3))
        self.assertTrue(
            any(
                'Дата документа обновлена у строк: 1.' in str(message)
                for message in response.wsgi_request._messages
            )
        )

    def test_bulk_report_date_rejects_empty_and_invalid_values(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            report_date=date(2024, 1, 1),
        )
        url = reverse('transactions:incoming_document', args=[document.pk])

        for report_date in ('', 'not-a-date'):
            with self.subTest(report_date=report_date):
                response = self.client.post(
                    url,
                    {
                        'action': 'update_report_date',
                        'report_date': report_date,
                    },
                )

                self.assertRedirects(response, url)
                self.assertTrue(
                    any(
                        'Укажите корректную дату документа.' in str(message)
                        for message in response.wsgi_request._messages
                    )
                )

        incoming.refresh_from_db()
        self.assertEqual(incoming.report_date, date(2024, 1, 1))

    def test_incoming_detail_creates_transaction_and_rejects_duplicate_post(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            raw_counts=[3],
            price=Decimal('12.50'),
            quantity=2,
            report_date=date(2025, 3, 4),
        )
        self.assertFalse(incoming.is_matched)
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        detail_response = self.client.get(detail_url)
        self.assertContains(
            detail_response,
            'value="create_transaction"',
        )
        self.assertContains(
            detail_response,
            'onclick="return confirm(\'Вы действительно хотите сохранить данные и создать транзакцию в основном журнале?\');"',
        )

        response = self.client.post(
            detail_url,
            {
                'action': 'create_transaction',
                'item': '',
                'report_date': 'not-a-date',
                'price': '0.01',
                'quantity': '-5',
            },
        )

        self.assertRedirects(
            response,
            reverse('transactions:incoming_document', args=[document.pk]),
        )
        incoming.refresh_from_db()
        self.assertIsNotNone(incoming.transaction_id)
        self.assertFalse(incoming.is_matched)
        self.assertEqual(incoming.processed_by, self.user)
        self.assertEqual(incoming.transaction.price, Decimal('12.50'))
        self.assertEqual(incoming.transaction.quantity, 2)
        self.assertEqual(
            timezone.localtime(incoming.transaction.created_at).date(),
            date(2025, 3, 4),
        )
        self.assertFalse(incoming.transaction.is_verified)
        created_transaction_id = incoming.transaction_id
        self.assertEqual(Transaction.objects.count(), 1)

        response = self.client.post(
            detail_url,
            {'action': 'create_transaction'},
        )

        self.assertRedirects(response, detail_url)
        self.assertTrue(
            any(
                'Эта строка уже проведена в журнал.' in str(message)
                for message in response.wsgi_request._messages
            )
        )
        incoming.refresh_from_db()
        self.assertEqual(incoming.transaction_id, created_transaction_id)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_incoming_detail_creation_saves_edited_fields_before_creating_transaction(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        self.item_type.is_product_group = True
        self.item_type.save(update_fields=['is_product_group'])
        updated_item = Item.objects.create(
            item_type=self.item_type,
            name='Обновленная позиция',
            handle='updated-incoming-item',
            price=Decimal('15.75'),
            order_number=2,
        )
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            raw_counts=[3],
            quantity=2,
        )
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        response = self.client.post(
            detail_url,
            {
                'action': 'create_transaction',
                'item': updated_item.pk,
                'report_date': '2025-03-05',
                'price': '15.00',
                'quantity': '3',
            },
        )

        self.assertRedirects(
            response,
            reverse('transactions:incoming_document', args=[document.pk]),
        )
        incoming.refresh_from_db()
        self.assertEqual(incoming.item_id, updated_item.pk)
        self.assertEqual(incoming.report_date, date(2025, 3, 5))
        self.assertEqual(incoming.price, Decimal('15.00'))
        self.assertEqual(incoming.quantity, 3)
        self.assertFalse(incoming.is_matched)
        self.assertEqual(incoming.transaction.item_id, updated_item.pk)
        self.assertEqual(incoming.transaction.price, Decimal('15.00'))
        self.assertEqual(incoming.transaction.quantity, 3)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_incoming_detail_creation_with_invalid_edits_renders_errors_without_creating(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        response = self.client.post(
            detail_url,
            {
                'action': 'create_transaction',
                'item': self.item.pk,
                'report_date': '2025-03-05',
                'price': '12.50',
                'quantity': 'not-a-number',
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('quantity', response.context['form'].errors)
        self.assertEqual(Transaction.objects.count(), 0)
        incoming.refresh_from_db()
        self.assertEqual(incoming.report_date, None)
        self.assertEqual(incoming.quantity, 1)

    def test_incoming_detail_creation_requires_a_selected_item(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            use_default_item=False,
        )
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        response = self.client.post(
            detail_url,
            {'action': 'create_transaction'},
        )

        self.assertRedirects(response, detail_url)
        self.assertTrue(
            any(
                'Выберите товар из справочника' in str(message)
                for message in response.wsgi_request._messages
            )
        )
        incoming.refresh_from_db()
        self.assertIsNone(incoming.transaction_id)
        self.assertEqual(Transaction.objects.count(), 0)

    def test_incoming_detail_creation_requires_a_report_date(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        response = self.client.post(
            detail_url,
            {
                'action': 'create_transaction',
                'item': self.item.pk,
                'report_date': '',
                'price': '12.50',
                'quantity': '1',
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('report_date', response.context['form'].errors)
        self.assertTrue(
            any(
                'обязательные поля' in str(message)
                for message in response.wsgi_request._messages
            )
        )
        incoming.refresh_from_db()
        self.assertIsNone(incoming.report_date)
        self.assertIsNone(incoming.transaction_id)
        self.assertEqual(Transaction.objects.count(), 0)

    def test_incoming_routes_require_login_and_review_permission(self):
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        self.client.logout()

        response = self.client.get(reverse('transactions:incoming_documents'))

        self.assertEqual(response.status_code, 302)

        self.client.force_login(self.other_user)
        response = self.client.get(reverse('transactions:incoming_documents'))
        self.assertEqual(response.status_code, 403)

        self.grant_permission(self.other_user, 'view_incomingtransaction')
        self.grant_permission(self.other_user, 'verify_transaction')
        response = self.client.get(reverse('transactions:incoming_documents'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get(reverse('transactions:home')).status_code,
            200,
        )

        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )
        detail_response = self.client.get(detail_url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertNotContains(detail_response, 'Создать транзакцию')

        response = self.client.post(
            detail_url,
            {'action': 'create_transaction'},
        )

        self.assertEqual(response.status_code, 403)
        incoming.refresh_from_db()
        self.assertIsNone(incoming.transaction_id)

    def test_incoming_row_can_be_corrected_and_soft_deleted(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        self.grant_permission(self.user, 'delete_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(
            document,
            raw_counts=[1, 1],
            quantity=1,
        )
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        response = self.client.post(
            detail_url,
            {
                'action': 'save',
                'item': self.item.pk,
                'report_date': timezone.localdate(document.created_at).isoformat(),
                'price': '12.50',
                'quantity': '2',
            },
        )

        self.assertRedirects(response, detail_url)
        incoming.refresh_from_db()
        self.assertEqual(
            incoming.report_date,
            timezone.localdate(document.created_at),
        )
        self.assertEqual(incoming.quantity, 2)
        self.assertTrue(incoming.is_matched)

        response = self.client.post(detail_url, {'action': 'delete'})

        self.assertRedirects(
            response,
            reverse('transactions:incoming_document', args=[document.pk]),
        )
        self.assertFalse(IncomingTransaction.objects.filter(pk=incoming.pk).exists())
        self.assertTrue(
            IncomingTransaction.objects.all_with_deleted().filter(
                pk=incoming.pk,
                is_deleted=True,
            ).exists()
        )

    def test_incoming_detail_requires_view_permission_and_gates_edit_delete_actions(self):
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        self.assertEqual(self.client.get(detail_url).status_code, 403)

        self.grant_permission(self.user, 'view_incomingtransaction')
        response = self.client.get(detail_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'disabled')
        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="action" value="delete"')
        self.assertContains(response, 'Создать транзакцию')

        self.user.user_permissions.remove(
            Permission.objects.get(
                content_type__app_label='transactions',
                codename='add_transaction',
            )
        )
        response = self.client.get(detail_url)
        self.assertNotContains(response, 'Создать транзакцию')
        response = self.client.post(
            detail_url,
            {'action': 'create_transaction'},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Transaction.objects.count(), 0)

        response = self.client.post(
            detail_url,
            {
                'action': 'save',
                'item': self.item.pk,
                'report_date': '2025-03-04',
                'price': '99.00',
                'quantity': '2',
            },
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(detail_url, {'action': 'delete'})
        self.assertEqual(response.status_code, 403)
        incoming.refresh_from_db()
        self.assertEqual(incoming.price, Decimal('12.50'))
        self.assertEqual(incoming.quantity, 1)

        self.grant_permission(self.user, 'change_incomingtransaction')
        response = self.client.post(
            detail_url,
            {
                'action': 'save',
                'item': self.item.pk,
                'report_date': '2025-03-04',
                'price': '99.00',
                'quantity': '2',
            },
        )
        self.assertRedirects(response, detail_url)
        incoming.refresh_from_db()
        self.assertEqual(incoming.price, Decimal('99.00'))
        self.assertEqual(incoming.quantity, 2)

        response = self.client.post(detail_url, {'action': 'delete'})
        self.assertEqual(response.status_code, 403)

        self.grant_permission(self.user, 'delete_incomingtransaction')
        response = self.client.post(detail_url, {'action': 'delete'})
        self.assertRedirects(
            response,
            reverse('transactions:incoming_document', args=[document.pk]),
        )
        self.assertTrue(
            IncomingTransaction.objects.all_with_deleted().filter(
                pk=incoming.pk,
                is_deleted=True,
            ).exists()
        )

    def test_processed_incoming_detail_is_read_only_even_with_action_permissions(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        self.grant_permission(self.user, 'change_incomingtransaction')
        self.grant_permission(self.user, 'delete_incomingtransaction')
        document = self.create_incoming_document()
        incoming = self.create_incoming_transaction(document)
        transaction = self.create_transaction(self.user)
        incoming.transaction = transaction
        incoming.save(update_fields=['transaction'])
        detail_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[incoming.pk],
        )

        response = self.client.get(detail_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Запись уже проведена в журнал. Транзакция №',
        )
        self.assertContains(response, 'disabled')
        self.assertNotContains(response, 'name="action" value="save"')
        self.assertNotContains(response, 'name="action" value="delete"')
        self.assertNotContains(response, 'Создать транзакцию')

        for action in ('save', 'delete'):
            with self.subTest(action=action):
                response = self.client.post(detail_url, {'action': action})
                self.assertEqual(response.status_code, 403)

        response = self.client.post(
            detail_url,
            {'action': 'create_transaction'},
        )
        self.assertRedirects(response, detail_url)
        self.assertTrue(
            any(
                'Эта строка уже проведена в журнал.' in str(message)
                for message in response.wsgi_request._messages
            )
        )

        incoming.refresh_from_db()
        self.assertEqual(incoming.transaction_id, transaction.pk)

    def test_home_incoming_documents_button_is_active_only_when_pending_rows_exist(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        response = self.client.get(reverse('transactions:home'))
        self.assertContains(response, 'Входящие документы')
        self.assertContains(response, 'disabled')

        document = self.create_incoming_document()
        self.create_incoming_transaction(document)
        response = self.client.get(reverse('transactions:home'))

        self.assertContains(
            response,
            f'href="{reverse("transactions:incoming_documents")}"',
        )
        self.assertContains(response, 'Документов: 1 / записей: 1')

    def test_home_hides_incoming_counts_without_view_permission(self):
        self.grant_permission(self.user, 'verify_transaction')
        document = self.create_incoming_document()
        self.create_incoming_transaction(document)

        response = self.client.get(reverse('transactions:home'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Входящие документы')
        self.assertEqual(response.context['incoming_transactions_count'], 0)
        self.assertEqual(response.context['incoming_documents_count'], 0)

    def test_incoming_view_permission_alone_grants_home_access_and_counts(self):
        document = self.create_incoming_document()
        self.create_incoming_transaction(document)
        reviewer = get_user_model().objects.create_user(
            username='incoming-reviewer',
            password='test-password',
        )
        self.grant_permission(reviewer, 'view_incomingtransaction')
        self.client.force_login(reviewer)

        response = self.client.get(reverse('transactions:home'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(reviewer.has_perm('transactions.view_transaction'))
        self.assertFalse(reviewer.has_perm('transactions.add_transaction'))
        self.assertFalse(reviewer.has_perm('transactions.verify_transaction'))
        self.assertContains(
            response,
            f'href="{reverse("transactions:incoming_documents")}"',
        )
        self.assertContains(response, 'Документов: 1 / записей: 1')
        self.assertEqual(response.context['incoming_transactions_count'], 1)
        self.assertEqual(response.context['incoming_documents_count'], 1)

    def test_incoming_detail_displays_actual_raw_counts_sum_and_handles_invalid_values(self):
        self.grant_permission(self.user, 'view_incomingtransaction')
        document = self.create_incoming_document()
        mismatched = self.create_incoming_transaction(
            document,
            raw_counts=[1, 1, 4],
            quantity=50,
        )
        mismatch_url = reverse(
            'transactions:incoming_transaction_detail',
            args=[mismatched.pk],
        )

        response = self.client.get(mismatch_url)

        self.assertContains(response, '[1, 1, 4]')
        self.assertContains(response, '(сумма: 6)')
        self.assertContains(response, 'Сумма (6) ≠ итог (50)')
        document_response = self.client.get(
            reverse('transactions:incoming_document', args=[document.pk])
        )
        self.assertContains(document_response, 'class="small text-warning-emphasis"')
        self.assertContains(
            document_response,
            'Сумма (6) не совпадает с итогом (50).',
        )

        matched = self.create_incoming_transaction(
            document,
            raw_counts=[1, 1, 4],
            quantity=6,
            row_number=2,
        )
        response = self.client.get(
            reverse(
                'transactions:incoming_transaction_detail',
                args=[matched.pk],
            )
        )
        self.assertContains(response, 'Сумма (6) = итог (6)')

        empty_counts = self.create_incoming_transaction(
            document,
            raw_counts=[],
            quantity=1,
            row_number=3,
        )
        response = self.client.get(
            reverse(
                'transactions:incoming_transaction_detail',
                args=[empty_counts.pk],
            )
        )
        self.assertContains(response, '[]')
        self.assertContains(response, '(сумма: 0)')

        invalid_counts = self.create_incoming_transaction(
            document,
            raw_counts=['not-a-number'],
            quantity=1,
            row_number=4,
        )
        response = self.client.get(
            reverse(
                'transactions:incoming_transaction_detail',
                args=[invalid_counts.pk],
            )
        )
        self.assertContains(response, 'сумма: не вычислена')
        self.assertContains(response, 'Сумма (не вычислена) ≠ итог (1)')
