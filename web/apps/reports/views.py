import re
from decimal import Decimal
from urllib.parse import urlencode

from directory.models import Item
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import (
    Case,
    CharField,
    DecimalField,
    ExpressionWrapper,
    F,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.functions import (
    Coalesce,
    ExtractDay,
    ExtractMonth,
    StrIndex,
    Substr,
)
from django.http import HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.functional import cached_property
from django.utils.http import content_disposition_header
from django.views.generic import ListView, TemplateView, View
from transactions.models import Transaction
from weasyprint import CSS, HTML
from weasyprint.text.fonts import FontConfiguration

from .forms import ReportDateRangeForm, ReportNameForm
from .models import Report, ReportType

REPORT_FONT_CONFIG = FontConfiguration()

REPORT_PRINT_CSS = CSS(
    string="""
        @page { size: A4 portrait; margin: 10mm; }
        html, body { height: auto !important; margin: 0 !important; color: black !important; }
        .report-page { display: block !important; height: auto !important; min-height: 0 !important; }
        h2 { margin: 0 0 4mm !important; font-size: 12pt !important; }
        h5 { font-size: 7pt !important; }
        table {
            flex: 1 1 0; height: 0; min-height: 0; margin: 0 0 6mm; box-shadow: none;
        }
        tbody { height: auto !important; }
        tr { break-inside: avoid; }
        td {
            padding: 2.2mm 2mm !important;
            line-height: 1.4 !important;
            color: black !important;
            font-size: 8pt !important;
        }
        .name-cell-tall { height: 70px !important; }
        .name-cell-medium { height: 50px !important; }
        .report-footer { margin: 0 !important; font-size: 7pt !important; }
        .report-actions, .alert-success { display: none !important; }
    """,
    font_config=REPORT_FONT_CONFIG,
)


def render_report_document(html, base_url):
    return HTML(string=html, base_url=base_url).render(
        stylesheets=[REPORT_PRINT_CSS],
        font_config=REPORT_FONT_CONFIG,
    )


def create_pdf_response(request, html, filename):
    document = render_report_document(
        html,
        base_url=request.build_absolute_uri('/'),
    )
    response = HttpResponse(
        document.write_pdf(),
        content_type='application/pdf',
    )
    safe_filename = re.sub(r'[\x00-\x1f\x7f/\\"]', '-', filename).strip(' .')
    if not safe_filename:
        safe_filename = 'report'
    if not safe_filename.lower().endswith('.pdf'):
        safe_filename = f'{safe_filename}.pdf'
    response['Content-Disposition'] = content_disposition_header(
        False,
        safe_filename,
    )
    return response


class BaseReportView(PermissionRequiredMixin, TemplateView):
    template_name = 'reports/report_date_range.html'
    permission_required = 'reports.add_report'
    raise_exception = False

    @cached_property
    def report_type_name(self):
        return ReportType.objects.values_list('name', flat=True).get(
            handle=self.report_handle,
        )

    @property
    def report_name_prefix(self):
        return f'{self.report_type_name} за'

    @property
    def pdf_filename_prefix(self):
        return self.report_name_prefix

    def get_date_range_form_context(self, form):
        return {
            'form': form,
            'report_handle': self.report_handle,
            'report_type_name': self.report_type_name,
        }

    def get_date_range_return_url(self, date_from, date_to):
        preset = self.request.GET.get('preset', 'custom')
        if preset not in {'week', 'last-week', '3', '5', 'custom'}:
            preset = 'custom'
        query = urlencode({
            'select_period': '1',
            'preserve_dates': '1',
            'preset': preset,
            'date_from': date_from.isoformat(),
            'date_to': date_to.isoformat(),
        })
        return f"{reverse('reports:generate_report', args=[self.report_handle])}?{query}"

    def get_unverified_transactions(self, date_from, date_to):
        return Transaction.objects.filter(
            is_deleted=False,
            is_verified=False,
            created_at__date__range=(date_from, date_to),
        )

    def get_unverified_count(self, date_from, date_to):
        return self.get_unverified_transactions(date_from, date_to).count()

    def get(self, request, *args, **kwargs):
        if request.GET.get('select_period') == '1':
            date_from = parse_date(request.GET.get('date_from', ''))
            date_to = parse_date(request.GET.get('date_to', ''))
            initial = {}
            if date_from:
                initial['date_from'] = date_from
            if date_to:
                initial['date_to'] = date_to
            preset = request.GET.get('preset', 'custom')
            if preset not in {'week', 'last-week', '3', '5', 'custom'}:
                preset = 'custom'
            context = self.get_date_range_form_context(
                ReportDateRangeForm(initial=initial),
            )
            context.update({
                'application_today': timezone.localdate(),
                'selected_preset': preset,
                'preserve_date_values': request.GET.get('preserve_dates') == '1',
            })
            return self.render_to_response(context)

        has_date_range = 'date_from' in request.GET or 'date_to' in request.GET
        form = ReportDateRangeForm(request.GET if has_date_range else None)
        if not has_date_range:
            context = self.get_date_range_form_context(form)
            context['application_today'] = timezone.localdate()
            return self.render_to_response(context)
        if not form.is_valid():
            context = self.get_date_range_form_context(form)
            context['application_today'] = timezone.localdate()
            return self.render_to_response(context, status=400)

        date_from = form.cleaned_data['date_from']
        date_to = form.cleaned_data['date_to']
        can_skip_unverified_check = (
            request.GET.get('skip_unverified_check') == '1'
            and request.user.has_perm('transactions.verify_transaction')
        )
        has_unverified = (
            not can_skip_unverified_check
            and self.get_unverified_transactions(date_from, date_to).exists()
        )
        if has_unverified:
            return redirect(
                self.get_unverified_review_url(
                    date_from,
                    date_to,
                    request.GET.get('preset', 'custom'),
                )
            )

        self.template_name = self.report_template_name
        return self.render_to_response(self.get_report_context(form))

    def post(self, request, *args, **kwargs):
        form = ReportDateRangeForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(
                self.get_date_range_form_context(form),
                status=400,
            )

        date_from = form.cleaned_data['date_from']
        date_to = form.cleaned_data['date_to']
        self.template_name = self.report_template_name
        context = self.get_report_context(form)
        context['is_saving'] = True
        html_dump = render_to_string(self.template_name, context, request=request)

        report_name = (
            f"{self.report_name_prefix} {date_from:%d.%m.%Y}"
            f"{f' - {date_to:%d.%m.%Y}' if date_from != date_to else ''}"
        )
        report_type_obj, _created = ReportType.objects.get_or_create(
            handle=self.report_handle,
            defaults={'name': self.report_type_name}
        )
        Report.objects.create(
            name=report_name,
            report_type=report_type_obj,
            created_by=request.user if request.user.is_authenticated else None,
            dump=html_dump
        )
        messages.success(request, f"'{report_name}' успешно сохранен")
        return redirect('reports:home')

    def get_unverified_review_url(self, date_from, date_to, preset='custom'):
        if preset not in {'week', 'last-week', '3', '5', 'custom'}:
            preset = 'custom'
        query = urlencode({
            'unverified': '1',
            'date_from': date_from.isoformat(),
            'date_to': date_to.isoformat(),
            'preset': preset,
            'report_handle': self.report_handle,
        })
        return f"{reverse('transactions:transaction_list')}?{query}"


class CashReportView(BaseReportView):
    report_handle = 'cash-report'
    report_template_name = 'reports/cash_report.html'
    pdf_url_name = 'reports:cash_report_pdf'

    def get_report_context(self, form):
        date_from = form.cleaned_data['date_from']
        date_to = form.cleaned_data['date_to']
        date_range = (date_from, date_to)

        prefix = "treby"
        treby_data = (
            Item.objects
            .filter(item_type__handle__istartswith=prefix)
            .values(
                'name', 
                'handle',
            )
            .annotate(
                total_quantity=Sum(
                    'transactions__quantity',
                    filter=Q(
                        transactions__is_deleted=False,
                        transactions__created_at__date__range=date_range,
                    ),
                )
            )
            .order_by('handle')
        )

        prefix = "product"
        product_total = (
            Transaction.objects
            .filter(
                item__item_type__is_product_group=True,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .aggregate(total_cost=Sum(F('quantity') * F('price')))
            .get('total_cost')
        )

        prefix = "candle"
        candle_total= (
            Transaction.objects
            .filter(
                item__item_type__handle__istartswith=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .aggregate(total_cost=Sum(F('quantity') * F('price')))
            .get('total_cost')
        )

        prefix = "debt-lend"
        debt_lend_total = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .aggregate(total_cost=Sum('price'))
            .get('total_cost')
        )

        prefix = "debt-repay"
        debt_repay_total = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .aggregate(total_cost=Sum('price'))
            .get('total_cost')
        )

        prefix = "qr-pay"
        qr_payment_data = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .order_by('created_at')
            .values('price')
        )
        
        prefix = "bank-receipt"
        bank_terminal_total = (
        Transaction.objects
        .filter(
            item__handle__iexact=prefix,
            is_deleted=False,
            created_at__date__range=date_range,
            )
                .aggregate(total_cost=Sum('price'))
                .get('total_cost')
            )
        bank_terminal_data_query = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .annotate(
                day_of_month=ExtractDay('created_at'),
                month=ExtractMonth('created_at'),
            )
            .order_by('created_at')
            .values('day_of_month', 'month', 'price')
        )

        if bank_terminal_data_query.count() > 8:
            first = list(bank_terminal_data_query[:3])
            last = list(bank_terminal_data_query.reverse()[:3])[::-1]
            bank_terminal_data = first + [None] +[None] + last
        else:
            bank_terminal_data = list(bank_terminal_data_query)

        prefix = "cash-register"
        cash_register_last = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .order_by('-created_at')
            .first()
        )

        prefix = "cash-deposit"
        cash_deposit_last = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .order_by('-created_at')
            .first()
        )

        prefix = "staff"
        staff_total = (
            Transaction.objects
            .filter(
                item__item_type__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .aggregate(total_cost=Sum(F('quantity') * F('price')))
            .get('total_cost')
        )
        staff_data = (
            Item.objects
            .filter(item_type__handle__iexact=prefix)
            .annotate(
                first_dash=StrIndex('handle', Value('-')),
                second_dash_in_tail=Case(
                    When(first_dash__gt=0, then=StrIndex(Substr('handle', F('first_dash') + 1), Value('-'))),
                    default=0
                ),
                second_dash=Case(
                    When(second_dash_in_tail__gt=0, then=F('first_dash') + F('second_dash_in_tail')),
                    default=0
                ),
                short_handle=Case(
                    When(second_dash__gt=0, then=Substr('handle', 1, F('second_dash') - 1)),
                    default=F('handle'),
                    output_field=CharField()
                )
            )
            .values('short_handle')
            .annotate(
                total_cost=Coalesce(
                    Sum(
                        ExpressionWrapper(
                            F('transactions__quantity') * F('transactions__price'),
                            output_field=DecimalField(max_digits=20, decimal_places=2),
                        ),
                        filter=Q(
                            transactions__is_deleted=False,
                            transactions__created_at__date__range=date_range,
                        ),
                    ),
                    Value(
                        Decimal('0.00'),
                        output_field=DecimalField(max_digits=20, decimal_places=2),
                    ),
                    output_field=DecimalField(max_digits=20, decimal_places=2),
                )
            )
            .order_by('short_handle')
        )

        prefix = "donate"
        donate_total = (
            Transaction.objects
            .filter(
                item__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .aggregate(total_cost=Sum('price'))
            .get('total_cost')
        )

        prefix = "other-treby"
        other_treby_data = (
            Transaction.objects
            .filter(
                item__item_type__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .values('item__name',
                    'item__handle')
            .annotate(total_cost=Sum('price'))
            .order_by('item__name')
        )

        prefix = "other-expense"
        other_expense_data = (
            Transaction.objects
            .filter(
                item__item_type__handle__iexact=prefix,
                is_deleted=False,
                created_at__date__range=date_range,
            )
            .values('item__name',
                    'item__handle')
            .annotate(total_cost=Sum('price'))
            .order_by('item__name')
        )

        bank_terminal_sales = bank_terminal_total - donate_total if bank_terminal_total and donate_total else 0

        context = {
            'report_handle': self.report_handle,
            'report_type_name': self.report_type_name,
            'pdf_url_name': self.pdf_url_name,
            'date_range_return_url': self.get_date_range_return_url(
                date_from,
                date_to,
            ),
            'treby_data': treby_data,
            'product_total': product_total,
            'candle_total': candle_total,
            'debt_lend_total': debt_lend_total,
            'debt_repay_total': debt_repay_total,
            'bank_terminal_total': bank_terminal_total,
            'bank_terminal_data': bank_terminal_data,
            'bank_terminal_sales': bank_terminal_sales,
            'staff_total': staff_total,
            'staff_data': staff_data,
            'cash_register_last': cash_register_last,
            'cash_deposit_last': cash_deposit_last,
            'donate_total': donate_total,
            'qr_payment_data': qr_payment_data,
            'other_treby_data': other_treby_data,
            'other_expense_data': other_expense_data,
            'not_verified_status': self.get_unverified_count(
                date_from,
                date_to,
            ),
            'unverified_review_url': self.get_unverified_review_url(
                date_from,
                date_to,
            ),
            'current_time': timezone.now(),
            'current_user': self.request.user,
            'date_from': date_from,
            'date_to': date_to,
            'is_saving': False,
        }
        return context


class ProductReportView(BaseReportView):
    report_handle = 'product-report'
    report_template_name = 'reports/product_report.html'
    pdf_url_name = 'reports:product_report_pdf'

    def get_report_transactions(self, date_from, date_to):
        return Transaction.objects.filter(
            item__item_type__is_product_group=True,
            is_deleted=False,
            created_at__date__range=(date_from, date_to),
        )

    def get_unverified_transactions(self, date_from, date_to):
        return self.get_report_transactions(date_from, date_to).filter(
            is_verified=False,
        )

    def get_report_context(self, form):
        date_from = form.cleaned_data['date_from']
        date_to = form.cleaned_data['date_to']
        transactions = self.get_report_transactions(date_from, date_to)
        rows = (
            transactions
            .values('item__name', 'price')
            .annotate(
                total_quantity=Sum('quantity'),
                total_cost=Sum(F('quantity') * F('price')),
            )
            .order_by('item__name', 'price')
        )
        total_cost = transactions.aggregate(
            total_cost=Sum(F('quantity') * F('price')),
        )['total_cost']

        return {
            'report_handle': self.report_handle,
            'report_type_name': self.report_type_name,
            'pdf_url_name': self.pdf_url_name,
            'date_range_return_url': self.get_date_range_return_url(
                date_from,
                date_to,
            ),
            'rows': rows,
            'overall_total_cost': total_cost or Decimal('0.00'),
            'date_from': date_from,
            'date_to': date_to,
            'current_time': timezone.now(),
            'current_user': self.request.user,
            'not_verified_status': self.get_unverified_count(
                date_from,
                date_to,
            ),
            'is_saving': False,
        }


class CandleReportView(BaseReportView):
    report_handle = 'candle-report'
    report_template_name = 'reports/candle_report.html'
    pdf_url_name = 'reports:candle_report_pdf'

    def get_report_transactions(self, date_from, date_to):
        return Transaction.objects.filter(
            item__item_type__handle='candle',
            is_deleted=False,
            created_at__date__range=(date_from, date_to),
        )

    def get_unverified_transactions(self, date_from, date_to):
        return self.get_report_transactions(date_from, date_to).filter(
            is_verified=False,
        )

    def get_report_context(self, form):
        date_from = form.cleaned_data['date_from']
        date_to = form.cleaned_data['date_to']
        transactions = self.get_report_transactions(date_from, date_to)
        rows = (
            transactions
            .values('item__name', 'price')
            .annotate(
                total_quantity=Sum('quantity'),
                total_cost=Sum(F('quantity') * F('price')),
            )
            .order_by('item__order_number', 'price')
        )
        total_cost = transactions.aggregate(
            total_cost=Sum(F('quantity') * F('price')),
        )['total_cost']

        return {
            'report_handle': self.report_handle,
            'report_type_name': self.report_type_name,
            'pdf_url_name': self.pdf_url_name,
            'date_range_return_url': self.get_date_range_return_url(
                date_from,
                date_to,
            ),
            'rows': rows,
            'overall_total_cost': total_cost or Decimal('0.00'),
            'date_from': date_from,
            'date_to': date_to,
            'current_time': timezone.now(),
            'current_user': self.request.user,
            'not_verified_status': self.get_unverified_count(
                date_from,
                date_to,
            ),
            'is_saving': False,
        }


class ReportPrintMixin:
    def get(self, request, *args, **kwargs):
        form = ReportDateRangeForm(request.GET)
        if not form.is_valid():
            context = self.get_date_range_form_context(form)
            context['application_today'] = timezone.localdate()
            return self.render_to_response(context, status=400)

        context = self.get_report_context(form)
        context['is_saving'] = True
        html = render_to_string(
            self.report_template_name,
            context,
            request=request,
        )
        date_from = form.cleaned_data['date_from']
        date_to = form.cleaned_data['date_to']
        filename = self.get_pdf_filename(date_from, date_to)
        return create_pdf_response(request, html, filename)

    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def get_pdf_filename(self, date_from, date_to):
        return (
            f'{self.pdf_filename_prefix} '
            f'{date_from:%Y-%m-%d}-{date_to:%Y-%m-%d}'
        )


class SavedReportPrintView(PermissionRequiredMixin, View):
    permission_required = 'reports.view_report'
    raise_exception = True

    def get(self, request, report_id):
        report = get_object_or_404(Report, id=report_id)
        if request.GET.get('format') == 'pdf':
            return create_pdf_response(
                request,
                report.dump,
                report.name,
            )
        return HttpResponse(
            report.dump,
            content_type='text/html; charset=utf-8',
        )


class CashReportPrintView(ReportPrintMixin, CashReportView):
    pass


class ProductReportPrintView(ReportPrintMixin, ProductReportView):
    pass


class CandleReportPrintView(ReportPrintMixin, CandleReportView):
    pass


class ReportManageView(PermissionRequiredMixin, View):
    permission_required = ('reports.change_report', 'reports.delete_report')
    raise_exception = True
    template_name = 'reports/report_manage.html'

    def has_permission(self):
        return any(
            self.request.user.has_perm(permission)
            for permission in self.get_permission_required()
        )

    def get_report(self, report_id):
        return get_object_or_404(Report, id=report_id)

    def get(self, request, report_id, *args, **kwargs):
        report = self.get_report(report_id)
        return self.render_page(request, report, ReportNameForm(initial={'name': report.name}))

    def post(self, request, report_id, *args, **kwargs):
        report = self.get_report(report_id)
        action = request.POST.get('action')

        if action == 'rename':
            if not request.user.has_perm('reports.change_report'):
                raise PermissionDenied
            form = ReportNameForm(request.POST)
            if not form.is_valid():
                return self.render_page(request, report, form, status=400)
            report.name = form.cleaned_data['name']
            report.save(update_fields=['name'])
            messages.success(request, 'Название отчета изменено.')
            return redirect('reports:home')

        if action == 'delete':
            if not request.user.has_perm('reports.delete_report'):
                raise PermissionDenied
            report.delete()
            messages.success(request, 'Отчет удален.')
            return redirect('reports:home')

        raise PermissionDenied

    def render_page(self, request, report, form, status=200):
        return render(
            request,
            self.template_name,
            {
                'report': report,
                'form': form,
            },
            status=status,
        )


REPORT_CLASSES_REGISTRY = {
    'cash-report': CashReportView,
    'candle-report': CandleReportView,
    'product-report': ProductReportView,
}


class DynamicReportRouterView(PermissionRequiredMixin, View):
    """Принимает строковый ключ из БД и вызывает привязанный класс Python"""
    permission_required = 'reports.add_report'
    raise_exception = False

    def dispatch(self, request, *args, **kwargs):
        handle_key = kwargs.get('handle_key')
        print(f"DynamicReportRouterView: handle_key = {handle_key}")  # Для отладки
        # Ищем класс в нашем реестре кодов
        target_view_class = REPORT_CLASSES_REGISTRY.get(handle_key)
        
        if target_view_class:
            # Динамически вызываем метод .as_view() у найденного класса и передаем ему управление
            return target_view_class.as_view()(request, *args, **kwargs)
        
        # Если класс в коде еще не написан, возвращаем пользователя в архив
        messages.error(request, "Этот тип документа еще не поддерживается системой.")
        return redirect('reports:home')


class ReportTypeSelectView(PermissionRequiredMixin, ListView):
    model = ReportType
    template_name = 'reports/report_type_select.html'
    context_object_name = 'report_types'
    permission_required = 'reports.add_report'
    raise_exception = False

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        
        # Получаем список всех handle-ключей, под которые написан код
        active_handles = list(REPORT_CLASSES_REGISTRY.keys())
        
        context['active_handles'] = active_handles
        return context


class ReportListView(PermissionRequiredMixin, ListView):
    model = Report
    template_name = 'reports/report_list.html'
    context_object_name = 'reports'
    permission_required = 'reports.view_report'
    raise_exception = False

    paginate_by = 5

    def get_queryset(self):
        return Report.objects.select_related('report_type', 'created_by').order_by('-created_at')