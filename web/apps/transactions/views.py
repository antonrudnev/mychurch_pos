from datetime import timedelta
from urllib.parse import urlencode

from directory.models import Item, ItemType
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction as db_transaction
from django.db.models import Exists, F, Func, Max, OuterRef, Prefetch, Q
from django.db.models.functions import TruncDate
from django.http import HttpResponseBadRequest, HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.text import slugify
from django.views.generic import ListView, TemplateView
from integrations.models import IncomingDocument

from .forms import (
    IncomingDocumentReportDateForm,
    IncomingTransactionReviewForm,
    NewOpenListItemForm,
    NewProductTransactionForm,
    TransactionForm,
    TransactionManageForm,
)
from .models import IncomingTransaction, Transaction
from .services.incoming_review import (
    create_transaction_for_incoming,
    create_transactions_for_matched_incoming,
    delete_pending_incoming_for_document,
    update_pending_incoming_report_date,
)


def get_unique_item_handle(name):
    base_handle = slugify(name, allow_unicode=True)[:100] or 'product'
    handle = base_handle
    suffix = 2
    while Item.objects.filter(handle=handle).exists():
        suffix_text = f'-{suffix}'
        handle = f'{base_handle[:100 - len(suffix_text)]}{suffix_text}'
        suffix += 1
    return handle


def get_review_preset(request):
    preset = request.GET.get('preset', 'custom')
    if preset not in {'week', 'last-week', '3', '5', 'custom'}:
        return 'custom'
    return preset


def get_review_report_handle(request):
    from reports.views import REPORT_CLASSES_REGISTRY

    report_handle = request.GET.get('report_handle')
    if report_handle not in REPORT_CLASSES_REGISTRY:
        return 'cash-report'
    return report_handle


class TransactionHomeView(PermissionRequiredMixin, TemplateView):
    template_name = 'transactions/transaction_home.html'
    permission_required = 'transactions.view_transaction'
    raise_exception = True

    def has_permission(self):
        return any(
            self.request.user.has_perm(permission)
            for permission in (
                'transactions.view_transaction',
                'transactions.add_transaction',
                'transactions.verify_transaction',
                'transactions.view_incomingtransaction',
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.user.has_perm(
            'transactions.view_incomingtransaction'
        ):
            pending = IncomingTransaction.objects.filter(transaction__isnull=True)
            context['incoming_transactions_count'] = pending.count()
            context['incoming_documents_count'] = (
                pending.values('document_id').distinct().count()
            )
        else:
            context['incoming_transactions_count'] = 0
            context['incoming_documents_count'] = 0
        return context


class IncomingReviewPermissionMixin(LoginRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not (
            request.user.has_perm('transactions.view_incomingtransaction')
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class IncomingDocumentsView(IncomingReviewPermissionMixin, ListView):
    template_name = 'transactions/incoming_documents.html'
    context_object_name = 'documents'

    def get_queryset(self):
        active_rows = IncomingTransaction.objects.filter(is_deleted=False)
        pending_rows = active_rows.filter(
            transaction__isnull=True
        ).select_related('item', 'document')
        return (
            IncomingDocument.objects.filter(
                incoming_transactions__is_deleted=False,
                incoming_transactions__transaction__isnull=True,
            )
            .distinct()
            .prefetch_related(
                Prefetch(
                    'incoming_transactions',
                    queryset=active_rows.select_related('item'),
                    to_attr='active_incoming_rows',
                ),
                Prefetch(
                    'incoming_transactions',
                    queryset=pending_rows,
                    to_attr='pending_incoming_rows',
                ),
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        for document in context['documents']:
            active_rows = document.active_incoming_rows
            pending_rows = document.pending_incoming_rows
            document.incoming_total = sum(
                (row.total_cost for row in active_rows),
                start=0,
            )
            document.incoming_total_count = len(active_rows)
            document.incoming_pending_count = len(pending_rows)
            document.incoming_manual_review_count = sum(
                not row.is_matched for row in pending_rows
            )
        return context


class IncomingDocumentView(IncomingReviewPermissionMixin, TemplateView):
    template_name = 'transactions/incoming_document.html'

    def get_document(self):
        if not hasattr(self, '_incoming_document'):
            self._incoming_document = get_object_or_404(
                IncomingDocument,
                pk=self.kwargs['document_id'],
            )
        return self._incoming_document

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        document = self.get_document()
        rows = list(
            document.incoming_transactions.filter(is_deleted=False)
            .select_related('item', 'item__item_type')
            .prefetch_related(
                Prefetch(
                    'transaction',
                    queryset=Transaction.objects.all_with_deleted(),
                )
            )
            .order_by('row_number')
        )
        for row in rows:
            row.is_transaction_deleted = (
                row.transaction.is_deleted if row.transaction_id else False
            )
            row.review_reasons = (
                get_incoming_review_reasons(row) if not row.is_processed else []
            )

        doc_date = timezone.localdate(document.created_at)

        context.update({
            'document': document,
            'incoming_rows': rows,
            'document_total': sum(
                (row.total_cost for row in rows),
                start=0,
            ),
            'matched_rows_count': sum(
                not row.is_processed and row.is_matched for row in rows
            ),
            'pending_rows_count': sum(not row.is_processed for row in rows),
            'min_report_date': (doc_date - timedelta(days=15)).isoformat(),
            'max_report_date': (doc_date + timedelta(days=15)).isoformat(),
        })
        return context

    def post(self, request, *args, **kwargs):
        document = self.get_document()
        action = request.POST.get('action')
        if action == 'update_report_date':
            if not request.user.has_perm(
                'transactions.change_incomingtransaction'
            ):
                raise PermissionDenied

            form = IncomingDocumentReportDateForm(request.POST)
            if not form.is_valid():
                messages.error(
                    request,
                    'Укажите корректную дату документа.',
                )
                return redirect(
                    'transactions:incoming_document',
                    document_id=document.pk,
                )

            report_date = form.cleaned_data['report_date']
            doc_date = timezone.localdate(document.created_at)
            if abs((report_date - doc_date).days) > 15:
                messages.error(
                    request,
                    'Дата документа не может отличаться от входящей более чем на 15 дней.',
                )
                return redirect(
                    'transactions:incoming_document',
                    document_id=document.pk,
                )

            updated_count = update_pending_incoming_report_date(
                document,
                report_date,
            )
            if updated_count:
                messages.success(
                    request,
                    f'Дата документа обновлена у строк: {updated_count}.',
                )
            else:
                messages.warning(
                    request,
                    'В документе нет необработанных строк для обновления даты.',
                )
            return redirect(
                'transactions:incoming_document',
                document_id=document.pk,
            )
        if action == 'delete_all':
            if not request.user.has_perm(
                'transactions.delete_incomingtransaction'
            ):
                raise PermissionDenied
            deleted_count = delete_pending_incoming_for_document(document)
            messages.success(
                request,
                f'Содержимое документа удалено. Удалено строк: {deleted_count}.',
            )
            return redirect('transactions:incoming_documents')
        if action != 'add_matched':
            raise PermissionDenied
        if not request.user.has_perm('transactions.add_transaction'):
            raise PermissionDenied
        try:
            created = create_transactions_for_matched_incoming(
                document,
                request.user,
            )
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
            return redirect('transactions:incoming_document', document_id=document.pk)

        messages.success(
            request,
            f'Добавлено транзакций: {len(created)}.',
        )
        if IncomingTransaction.objects.filter(
            document=document,
            transaction__isnull=True,
            is_deleted=False,
        ).exists():
            return redirect('transactions:incoming_document', document_id=document.pk)
        return redirect('transactions:incoming_documents')


class IncomingTransactionDetailView(IncomingReviewPermissionMixin, TemplateView):
    template_name = 'transactions/incoming_transaction_detail.html'

    def get_incoming_transaction(self):
        if not hasattr(self, '_incoming_transaction'):
            self._incoming_transaction = get_object_or_404(
                IncomingTransaction.objects.select_related(
                    'document',
                    'item',
                    'item__item_type',
                    'transaction',
                ),
                pk=self.kwargs['pk'],
            )
        return self._incoming_transaction

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        incoming_transaction = self.get_incoming_transaction()
        incoming_transaction.review_reasons = get_incoming_review_reasons(
            incoming_transaction
        )
        incoming_transaction.match_checks = get_incoming_match_checks(
            incoming_transaction
        )
        can_edit_incoming_transaction = (
            not incoming_transaction.is_processed
            and self.request.user.has_perm(
                'transactions.change_incomingtransaction'
            )
        )
        can_delete_incoming_transaction = (
            not incoming_transaction.is_processed
            and self.request.user.has_perm(
                'transactions.delete_incomingtransaction'
            )
        )
        form = kwargs.get('form')
        if form is None:
            form = IncomingTransactionReviewForm(instance=incoming_transaction)
        if not can_edit_incoming_transaction:
            for field in form.fields.values():
                field.disabled = True

        context.update({
            'incoming_transaction': incoming_transaction,
            'form': form,
            'can_edit_incoming_transaction': can_edit_incoming_transaction,
            'can_delete_incoming_transaction': can_delete_incoming_transaction,
        })
        return context

    def post(self, request, *args, **kwargs):
        incoming_transaction = self.get_incoming_transaction()
        action = request.POST.get('action')
        if action == 'create_transaction':
            has_add_permission = request.user.has_perm(
                'transactions.add_transaction'
            )
            if not has_add_permission:
                raise PermissionDenied
            if incoming_transaction.is_processed:
                messages.error(
                    request,
                    'Эта строка уже проведена в журнал.',
                )
                return redirect(
                    'transactions:incoming_transaction_detail',
                    pk=incoming_transaction.pk,
                )

            can_create_transaction = (
                not incoming_transaction.is_processed and has_add_permission
            )
            if not can_create_transaction:
                raise PermissionDenied
            form = None
            if request.user.has_perm(
                'transactions.change_incomingtransaction'
            ):
                form = IncomingTransactionReviewForm(
                    request.POST,
                    instance=incoming_transaction,
                )
                if not form.is_valid():
                    return self.render_to_response(
                        self.get_context_data(form=form),
                        status=400,
                    )
                transaction_values = form.cleaned_data
            else:
                transaction_values = {
                    'item': incoming_transaction.item,
                    'report_date': incoming_transaction.report_date,
                    'price': incoming_transaction.price,
                    'quantity': incoming_transaction.quantity,
                }

            missing_fields = []
            if transaction_values.get('item') is None:
                missing_fields.append(
                    ('item', 'Выберите товар из справочника.')
                )
            if transaction_values.get('report_date') is None:
                missing_fields.append(
                    ('report_date', 'Укажите дату документа.')
                )
            if transaction_values.get('price') is None:
                missing_fields.append(('price', 'Укажите цену.'))
            if transaction_values.get('quantity') is None:
                missing_fields.append(('quantity', 'Укажите количество.'))
            if (
                transaction_values.get('price') is not None
                and transaction_values['price'] < 0
            ):
                missing_fields.append(('price', 'Цена не может быть отрицательной.'))
            if (
                transaction_values.get('quantity') is not None
                and transaction_values['quantity'] < 1
            ):
                missing_fields.append(
                    ('quantity', 'Количество должно быть больше нуля.')
                )
            if missing_fields:
                if form is not None:
                    for field_name, error in missing_fields:
                        form.add_error(field_name, error)
                    messages.error(
                        request,
                        'Заполните обязательные поля для создания транзакции.',
                    )
                    return self.render_to_response(
                        self.get_context_data(form=form),
                        status=400,
                    )
                messages.error(
                    request,
                    'Заполните обязательные поля для создания транзакции: '
                    + ' '.join(error for _, error in missing_fields),
                )
                return redirect(
                    'transactions:incoming_transaction_detail',
                    pk=incoming_transaction.pk,
                )
            try:
                with db_transaction.atomic():
                    if form is not None:
                        incoming_transaction = form.save()
                    create_transaction_for_incoming(incoming_transaction, request.user)
            except ValidationError as error:
                messages.error(request, ' '.join(error.messages))
                return redirect(
                    'transactions:incoming_transaction_detail',
                    pk=incoming_transaction.pk,
                )
            messages.success(request, 'Транзакция создана из входящей строки.')
            return redirect(
                'transactions:incoming_document',
                document_id=incoming_transaction.document_id,
            )

        if incoming_transaction.is_processed:
            raise PermissionDenied

        if action == 'delete':
            if not request.user.has_perm(
                'transactions.delete_incomingtransaction'
            ):
                raise PermissionDenied
            incoming_transaction.delete_soft()
            messages.success(request, 'Входящая строка удалена.')
            return redirect(
                'transactions:incoming_document',
                document_id=incoming_transaction.document_id,
            )
        if action != 'save':
            raise PermissionDenied
        if not request.user.has_perm(
            'transactions.change_incomingtransaction'
        ):
            raise PermissionDenied

        form = IncomingTransactionReviewForm(
            request.POST,
            instance=incoming_transaction,
        )
        if not form.is_valid():
            return self.render_to_response(
                self.get_context_data(form=form),
                status=400,
            )
        form.save()
        messages.success(request, 'Входящая строка сохранена.')
        return redirect(
            'transactions:incoming_transaction_detail',
            pk=incoming_transaction.pk,
        )


def get_incoming_review_reasons(incoming_transaction):
    reasons = []
    checks = get_incoming_match_checks(incoming_transaction)
    if not checks['item']:
        reasons.append('Товар не найден.')
    if not checks['date']:
        reasons.append('Дата некорректна.')
    raw_counts = incoming_transaction.raw_counts
    if not isinstance(raw_counts, list) or not raw_counts:
        total = (
            checks['raw_counts_sum']
            if checks['raw_counts_sum'] is not None
            else 'не вычислена'
        )
        reasons.append(f'Ряд количеств не распознан (сумма: {total}).')
    elif not checks['counts']:
        if checks['raw_counts_sum'] is None:
            reasons.append('Распознанный ряд количеств некорректен.')
        else:
            reasons.append(
                f"Сумма ({checks['raw_counts_sum']}) "
                f"не совпадает с итогом ({incoming_transaction.quantity})."
            )
    if checks['item'] and not checks['price']:
        reasons.append('Цена не совпадает.')
    return reasons


def get_incoming_match_checks(incoming_transaction):
    return incoming_transaction.get_match_checks()

class TransactionListView(PermissionRequiredMixin, ListView):
    model = Transaction
    template_name = 'transactions/transaction_list.html'
    context_object_name = 'transactions'
    permission_required = 'transactions.view_transaction'
    raise_exception = True
    paginate_by = 5

    def has_permission(self):
        return (
            self.request.GET.get('unverified') == '1'
            and (
                self.request.user.has_perm('transactions.verify_transaction')
                or self.request.user.has_perm('reports.add_report')
            )
        ) or self.request.user.has_perm('transactions.view_transaction')

    def get_queryset(self):
        queryset = Transaction.objects.select_related(
            'item',
            'item__item_type',
            'cashier',
            'incoming_source__document',
        )
        if not self.request.user.has_perm('transactions.view_all_transactions'):
            queryset = queryset.filter(cashier=self.request.user)

        if self.search_query:
            if connection.vendor == 'sqlite':
                normalized_query = self.search_query.casefold()
                connection.ensure_connection()
                connection.connection.create_function(
                    'unicode_casefold',
                    1,
                    str.casefold,
                )
                queryset = queryset.alias(
                    casefolded_item_name=Func(
                        F('item__name'),
                        function='unicode_casefold',
                    )
                ).filter(casefolded_item_name__contains=normalized_query)
            else:
                queryset = queryset.filter(item__name__icontains=self.search_query)
        return queryset.order_by('-created_at')

    def get(self, request, *args, **kwargs):
        if request.GET.get('unverified') == '1':
            query = urlencode(request.GET, doseq=True)
            review_url = reverse('transactions:unverified_review')
            return redirect(f'{review_url}?{query}' if query else review_url)

        self.search_query = request.GET.get('q', '').strip()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_query'] = self.search_query
        query = {'q': self.search_query} if self.search_query else {}
        encoded_query = urlencode(query)
        context['list_query_prefix'] = f'{encoded_query}&' if encoded_query else ''
        context['reset_search_url'] = reverse('transactions:transaction_list')
        return context


class UnverifiedTransactionReviewView(PermissionRequiredMixin, ListView):
    model = Transaction
    template_name = 'transactions/unverified_review.html'
    context_object_name = 'transactions'
    permission_required = (
        'transactions.verify_transaction',
        'reports.add_report',
    )
    raise_exception = True
    paginate_by = 5

    def has_permission(self):
        return (
            self.request.user.has_perm('transactions.verify_transaction')
            or self.request.user.has_perm('reports.add_report')
        )

    def get(self, request, *args, **kwargs):
        self.date_from = parse_date(request.GET.get('date_from', ''))
        self.date_to = parse_date(request.GET.get('date_to', ''))
        if (
            self.date_from is None
            or self.date_to is None
            or self.date_from > self.date_to
        ):
            return HttpResponseBadRequest(
                'A valid transaction date range is required.',
            )
        self.period_preset = get_review_preset(request)
        self.report_handle = get_review_report_handle(request)
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        queryset = Transaction.objects.filter(
            is_verified=False,
            created_at__date__range=(self.date_from, self.date_to),
        ).select_related(
            'item',
            'item__item_type',
            'cashier',
            'incoming_source__document',
        )
        if self.report_handle == 'candle-report':
            queryset = queryset.filter(item__item_type__handle='candle')
        elif self.report_handle == 'product-report':
            queryset = queryset.filter(item__item_type__is_product_group=True)
        return queryset.order_by('-created_at')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({
            'date_from': self.date_from,
            'date_to': self.date_to,
            'period_preset': self.period_preset,
            'report_handle': self.report_handle,
            'is_verification_review': True,
            'review_query': urlencode({
                'unverified': '1',
                'date_from': self.date_from.isoformat(),
                'date_to': self.date_to.isoformat(),
                'preset': self.period_preset,
                'report_handle': self.report_handle,
            }) + '&',
            'can_proceed_report': (
                self.request.user.has_perm('transactions.verify_transaction')
                and self.request.user.has_perm('reports.add_report')
            ),
        })
        report_query = urlencode({
            'date_from': self.date_from.isoformat(),
            'date_to': self.date_to.isoformat(),
            'preset': self.period_preset,
            'skip_unverified_check': '1',
            'report_handle': self.report_handle,
        })
        context['proceed_report_url'] = (
            f"{reverse('reports:generate_report', args=[self.report_handle])}?"
            f'{report_query}'
        )
        context['report_return_url'] = (
            f"{reverse('reports:generate_report', args=[self.report_handle])}?"
            f"{urlencode({
                'select_period': '1',
                'preserve_dates': '1',
                'preset': self.period_preset,
                'date_from': self.date_from.isoformat(),
                'date_to': self.date_to.isoformat(),
                'report_handle': self.report_handle,
            })}"
        )
        from reports.models import ReportType

        context['report_name'] = ReportType.objects.values_list(
            'name',
            flat=True,
        ).get(handle=self.report_handle)
        return context


class TransactionManageView(TemplateView):
    template_name = 'transactions/transaction_manage.html'

    def get_incoming_document_id(self, request):
        value = request.GET.get('incoming_document', '')
        if (
            not value.isdecimal()
            or not request.user.has_perm(
                'transactions.view_incomingtransaction'
            )
        ):
            return None
        normalized_value = value.lstrip('0')
        if not normalized_value or len(normalized_value) > 19:
            return None
        document_id = int(normalized_value)
        if document_id <= 0 or document_id > 9223372036854775807:
            return None
        if not IncomingDocument.objects.filter(pk=document_id).exists():
            return None
        return document_id

    def get_transaction_list_url(self, request):
        incoming_document_id = self.get_incoming_document_id(request)
        if incoming_document_id is not None:
            return reverse(
                'transactions:incoming_document',
                kwargs={'document_id': incoming_document_id},
            )
        query = self.get_review_query(request)
        if query:
            if request.GET.get('unverified') == '1':
                return self.get_unverified_review_url(request)
            return f"{reverse('transactions:transaction_list')}?{query}"
        return reverse('transactions:transaction_list')

    def get_unverified_review_url(self, request):
        date_from = parse_date(request.GET.get('date_from', ''))
        date_to = parse_date(request.GET.get('date_to', ''))
        query = {}
        if date_from is not None and date_to is not None and date_from <= date_to:
            query.update({
                'date_from': date_from.isoformat(),
                'date_to': date_to.isoformat(),
                'preset': get_review_preset(request),
                'report_handle': get_review_report_handle(request),
            })
        page = request.GET.get('page')
        if page and page.isdecimal() and len(page) <= 9:
            query['page'] = page
        review_url = reverse('transactions:unverified_review')
        encoded_query = urlencode(query)
        return f'{review_url}?{encoded_query}' if encoded_query else review_url

    def get_review_query(self, request):
        query = {}
        if request.GET.get('unverified') == '1':
            date_from = parse_date(request.GET.get('date_from', ''))
            date_to = parse_date(request.GET.get('date_to', ''))
            if (
                date_from is not None
                and date_to is not None
                and date_from <= date_to
            ):
                query.update({
                    'unverified': '1',
                    'date_from': date_from.isoformat(),
                    'date_to': date_to.isoformat(),
                    'preset': get_review_preset(request),
                    'report_handle': get_review_report_handle(request),
                })
        search_query = request.GET.get('q', '').strip()
        if search_query:
            query['q'] = search_query
        page = request.GET.get('page')
        if page and page.isdecimal() and len(page) <= 9:
            query['page'] = page
        return urlencode(query) if query else ''

    def can_manage_transaction(self, user):
        return (
            not self.transaction.is_verified
            or user.has_perm('transactions.verify_transaction')
        )

    def dispatch(self, request, *args, **kwargs):
        incoming_document_id = self.get_incoming_document_id(request)
        transaction_manager = (
            Transaction.objects.all_with_deleted()
            if incoming_document_id is not None
            else Transaction.objects
        )
        try:
            self.transaction = transaction_manager.select_related(
                'item',
                'item__item_type',
                'cashier',
                'verified_by',
                'incoming_source__document',
            ).get(pk=kwargs['transaction_id'])
        except Transaction.DoesNotExist:
            return HttpResponseNotFound()

        is_report_review = (
            request.GET.get('unverified') == '1'
            and request.user.has_perm('reports.add_report')
            and not self.transaction.is_verified
        )
        if is_report_review:
            date_from = parse_date(request.GET.get('date_from', ''))
            date_to = parse_date(request.GET.get('date_to', ''))
            is_report_review = (
                date_from is not None
                and date_to is not None
                and date_from <= date_to
                and date_from <= self.transaction.created_at.date() <= date_to
            )

        if (
            not request.user.has_perm('transactions.view_transaction')
            and not is_report_review
        ):
            raise PermissionDenied

        can_view_all = (
            request.user.has_perm('transactions.view_all_transactions')
            or request.user.has_perm('transactions.verify_transaction')
        )
        if (
            self.transaction.cashier_id != request.user.pk
            and not can_view_all
            and not is_report_review
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        return self.render_page(request, TransactionManageForm(instance=self.transaction))

    def post(self, request, *args, **kwargs):
        if self.transaction.is_deleted:
            raise PermissionDenied

        action = request.POST.get('action')
        if action == 'save':
            if (
                not request.user.has_perm('transactions.change_transaction')
                or self.transaction.is_verified
            ):
                raise PermissionDenied
            form = TransactionManageForm(request.POST, instance=self.transaction)
            if not form.is_valid():
                return self.render_page(request, form, status=400)
            form.save()
            messages.success(request, 'Транзакция изменена.')
            return redirect(self.get_transaction_list_url(request))

        if action == 'delete':
            if (
                not request.user.has_perm('transactions.delete_transaction')
                or not self.can_manage_transaction(request.user)
            ):
                raise PermissionDenied
            self.transaction.delete_soft()
            messages.success(request, 'Транзакция удалена.')
            return redirect(self.get_transaction_list_url(request))

        if action == 'save_and_verify':
            if (
                not request.user.has_perm('transactions.verify_transaction')
                or not request.user.has_perm('transactions.change_transaction')
                or self.transaction.is_verified
            ):
                raise PermissionDenied

            form = TransactionManageForm(request.POST, instance=self.transaction)
            if not form.is_valid():
                return self.render_page(request, form, status=400)

            self.transaction = form.save(commit=False)
            self.transaction.is_verified = True
            self.transaction.verified_by = request.user
            self.transaction.save()
            form.save_m2m()
            messages.success(request, 'Транзакция подтверждена.')
            return redirect(self.get_transaction_list_url(request))

        if action == 'toggle_verification':
            if not request.user.has_perm('transactions.verify_transaction'):
                raise PermissionDenied

            if (
                not self.transaction.is_verified
                and request.user.has_perm('transactions.change_transaction')
            ):
                form = TransactionManageForm(
                    request.POST,
                    instance=self.transaction,
                )
                if not form.is_valid():
                    return self.render_page(request, form, status=400)
                self.transaction = form.save(commit=False)

            self.transaction.is_verified = not self.transaction.is_verified
            self.transaction.verified_by = (
                request.user if self.transaction.is_verified else None
            )
            self.transaction.save()
            messages.success(
                request,
                'Транзакция подтверждена.'
                if self.transaction.is_verified
                else 'Подтверждение транзакции снято.',
            )
            manage_url = reverse(
                'transactions:transaction_manage',
                args=[self.transaction.pk],
            )
            review_query = self.get_review_query(request)
            incoming_document_id = self.get_incoming_document_id(request)
            if incoming_document_id is not None:
                incoming_query = urlencode({
                    'incoming_document': incoming_document_id,
                })
                review_query = (
                    f'{review_query}&{incoming_query}'
                    if review_query
                    else incoming_query
                )
            if request.GET.get('unverified') == '1' and incoming_document_id is None:
                return redirect(self.get_unverified_review_url(request))
            if review_query:
                manage_url = f'{manage_url}?{review_query}'
            return redirect(manage_url)

        raise PermissionDenied

    def render_page(self, request, form, status=200):
        can_change_transaction = (
            not self.transaction.is_deleted
            and request.user.has_perm('transactions.change_transaction')
            and not self.transaction.is_verified
        )
        can_verify_transaction = (
            not self.transaction.is_deleted
            and request.user.has_perm('transactions.verify_transaction')
        )
        return render(
            request,
            self.template_name,
            {
                'transaction': self.transaction,
                'form': form,
                'transaction_list_url': self.get_transaction_list_url(request),
                'can_change_transaction': can_change_transaction,
                'can_verify_transaction': can_verify_transaction,
                'can_edit_transaction_datetime': can_change_transaction,
                'can_view_all_transactions': request.user.has_perm(
                    'transactions.view_all_transactions'
                ),
                'can_delete_transaction': (
                    not self.transaction.is_deleted
                    and request.user.has_perm('transactions.delete_transaction')
                    and self.can_manage_transaction(request.user)
                ),
            },
            status=status,
        )


class ItemTypeSelectView(LoginRequiredMixin, PermissionRequiredMixin, ListView):
    model = ItemType
    template_name = 'transactions/item_type_select.html'
    context_object_name = 'item_types'
    permission_required = 'transactions.add_transaction'
    raise_exception = True

    def get_queryset(self):
        return self.get_item_types(is_product_group=False)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['is_product_group_page'] = False
        return context

    def get_item_types(self, *, is_product_group):
        available_items = Item.objects.filter(
            item_type_id=OuterRef('pk'),
            is_active=True,
        )
        return ItemType.objects.filter(
            is_product_group=is_product_group,
        ).annotate(
            has_items=Exists(available_items),
        ).order_by('order_number', 'name')


class ProductGroupSelectView(ItemTypeSelectView):
    def get_queryset(self):
        return self.get_item_types(is_product_group=True)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['is_product_group_page'] = True
        return context


class ProductSearchView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    template_name = 'transactions/product_search.html'
    permission_required = 'transactions.add_transaction'
    raise_exception = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        items = Item.objects.filter(
            item_type__is_product_group=True,
            is_active=True,
        ).select_related('item_type').order_by('name', 'item_type__name')
        selected_item_id = self.request.GET.get('item')
        context['items'] = items
        context['selected_item'] = (
            get_object_or_404(items, pk=selected_item_id)
            if selected_item_id is not None
            else None
        )
        selected_item = context['selected_item']
        if selected_item is not None:
            if selected_item.price is None:
                context['selected_item_price'] = 'Не указана'
            elif selected_item.price == 0:
                context['selected_item_price'] = 'Сумма по запросу'
            else:
                context['selected_item_price'] = f'{selected_item.price} руб.'
        return context


class NewOpenListItemView(PermissionRequiredMixin, TemplateView):
    template_name = 'transactions/new_open_list_item.html'
    permission_required = 'transactions.add_transaction'
    raise_exception = True

    def dispatch(self, request, *args, **kwargs):
        self.item_type = get_object_or_404(
            ItemType,
            pk=kwargs['item_type_id'],
            is_open_list=True,
        )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        return self.render_form(request, NewOpenListItemForm())

    def post(self, request, *args, **kwargs):
        form = NewOpenListItemForm(request.POST)
        if not form.is_valid():
            return self.render_form(request, form, status=400)

        name = form.cleaned_data['name']
        price = form.cleaned_data['price']
        with db_transaction.atomic():
            normalized_name = name.casefold()
            items = Item.objects.filter(item_type=self.item_type).order_by('pk')
            item = next(
                (
                    candidate
                    for is_active in (True, False)
                    for candidate in items.filter(is_active=is_active).iterator()
                    if candidate.name.casefold() == normalized_name
                ),
                None,
            )
            if item is None:
                item = Item.objects.create(
                    item_type=self.item_type,
                    name=name,
                    handle=get_unique_item_handle(name),
                    price=price,
                )
            elif item.price != price or not item.is_active:
                item.price = price
                item.is_active = True
                item.save(update_fields=['price', 'is_active'])

            is_verified = request.user.has_perm('transactions.verify_transaction')
            Transaction.objects.create(
                item=item,
                price=price,
                cashier=request.user,
                is_verified=is_verified,
                verified_by=request.user if is_verified else None,
            )

        messages.success(request, 'Транзакция успешно создана.')
        return redirect(
            'transactions:product_group_select'
            if self.item_type.is_product_group
            else 'transactions:item_type_select'
        )

    def get_recent_items(self):
        return (
            Item.objects
            .filter(item_type=self.item_type, is_active=True)
            .annotate(
                last_used=Max(
                    'transactions__created_at',
                    filter=Q(transactions__is_deleted=False),
                )
            )
            .order_by(F('last_used').desc(nulls_last=True), 'name')
        )

    def render_form(self, request, form, status=200):
        recent_item_names = []
        item_prices = {}
        seen_names = set()
        for item in self.get_recent_items().iterator():
            normalized_name = item.name.casefold()
            if normalized_name in seen_names:
                continue
            seen_names.add(normalized_name)
            recent_item_names.append(item.name)
            if item.price is not None:
                item_prices[normalized_name] = str(item.price)

        return render(
            request,
            self.template_name,
            {
                'form': form,
                'item_type': self.item_type,
                'recent_item_names': recent_item_names,
                'item_prices': item_prices,
            },
            status=status,
        )


class NewProductTransactionView(PermissionRequiredMixin, TemplateView):
    template_name = 'transactions/new_product_transaction.html'
    permission_required = ('transactions.add_transaction', 'directory.add_item')
    raise_exception = True

    def get(self, request, *args, **kwargs):
        return self.render_form(request, NewProductTransactionForm())

    def post(self, request, *args, **kwargs):
        form = NewProductTransactionForm(request.POST)
        if not form.is_valid():
            return self.render_form(request, form, status=400)

        with db_transaction.atomic():
            name = form.cleaned_data['name'].strip()
            item = Item.objects.filter(name__iexact=name).first()
            if item is None and connection.vendor == 'sqlite':
                normalized_name = name.casefold()
                connection.ensure_connection()
                connection.connection.create_function(
                    'unicode_casefold',
                    1,
                    str.casefold,
                )
                item = (
                    Item.objects.alias(
                        casefolded_name=Func(
                            F('name'),
                            function='unicode_casefold',
                        )
                    )
                    .filter(casefolded_name=normalized_name)
                    .first()
                )
            if item is None:
                item_type_handle = 'product-other'
                item_type = ItemType.objects.filter(handle__iexact=item_type_handle).first()
                if item_type is None:
                    item_type = ItemType.objects.create(
                        name='Прочие товары',
                        handle=item_type_handle,
                        is_product_group=True,
                        order_number = 1000
                    )
                elif not item_type.is_product_group:
                    item_type.is_product_group = True
                    item_type.save(update_fields=['is_product_group'])

                item = Item.objects.create(
                    item_type=item_type,
                    name=name,
                    handle=get_unique_item_handle(name),
                    price=form.cleaned_data['price'],
                    is_active=form.cleaned_data['keep_active'],
                )
            elif not item.is_active and form.cleaned_data['keep_active']:
                item.is_active = True
                item.save(update_fields=['is_active'])

            is_verified = request.user.has_perm('transactions.verify_transaction')
            Transaction.objects.create(
                item=item,
                price=form.cleaned_data['price'],
                quantity=form.cleaned_data['quantity'],
                cashier=request.user,
                is_verified=is_verified,
                verified_by=request.user if is_verified else None,
            )

        messages.success(request, 'Транзакция успешно создана.')
        return redirect('transactions:product_group_select')

    def render_form(self, request, form, status=200):
        products = (
            Item.objects
            .filter(item_type__is_product_group=True, is_active=True)
            .annotate(
                last_used=Max(
                    TruncDate('transactions__created_at'),
                    filter=Q(transactions__is_deleted=False),
                )
            )
            .order_by(F('last_used').desc(nulls_last=True), 'name')
        )
        product_names = []
        product_prices = {}
        seen_names = set()
        for item in products.iterator():
            normalized_name = item.name.casefold()
            if normalized_name in seen_names:
                continue
            seen_names.add(normalized_name)
            product_names.append(item.name)
            if item.price is not None and item.price > 0:
                product_prices[normalized_name] = str(item.price)

        return render(
            request,
            self.template_name,
            {
                'form': form,
                'product_names': product_names,
                'product_prices': product_prices,
            },
            status=status,
        )


class TransactionCreateView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    template_name = 'transactions/transaction_form.html'
    permission_required = 'transactions.add_transaction'
    raise_exception = True

    def get(self, request, *args, **kwargs):
        self.item_type = get_object_or_404(ItemType, pk=kwargs['item_type_id'])
        selected_item_id = request.GET.get('item')
        selected_item = (
            get_object_or_404(
                Item,
                pk=selected_item_id,
                item_type=self.item_type,
                is_active=True,
            )
            if selected_item_id is not None
            else None
        )
        form = TransactionForm(
            item_type=self.item_type,
            selected_item=selected_item,
        )
        return self.render_form(request, form)

    def post(self, request, *args, **kwargs):
        self.item_type = get_object_or_404(ItemType, pk=kwargs['item_type_id'])
        form = TransactionForm(
            request.POST,
            item_type=self.item_type,
        )
        if not form.is_valid():
            return self.render_form(request, form, status=400)

        transaction = form.save(commit=False)
        with db_transaction.atomic():
            transaction.cashier = request.user
            transaction.is_verified = request.user.has_perm(
                'transactions.verify_transaction'
            )
            transaction.verified_by = (
                request.user if transaction.is_verified else None
            )
            transaction.save()
        messages.success(request, 'Транзакция успешно создана.')
        return redirect('transactions:item_type_select')

    def render_form(
        self,
        request,
        form,
        status=200,
    ):
        return_url = (
            (
                f"{reverse('transactions:product_search')}?"
                f"{urlencode({'item': request.GET['item']})}"
            )
            if request.GET.get('item')
            else (
                reverse('transactions:product_group_select')
                if self.item_type.is_product_group
                else reverse('transactions:item_type_select')
            )
        )
        return render(
            request,
            self.template_name,
            {
                'form': form,
                'item_type': self.item_type,
                'return_url': return_url,
            },
            status=status,
        )
