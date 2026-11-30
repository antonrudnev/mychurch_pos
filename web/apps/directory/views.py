import json

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView

from .models import Item, ItemType


class ItemForm(forms.ModelForm):
    class Meta:
        model = Item
        fields = ('item_type', 'name', 'price', 'order_number')
        widgets = {
            'item_type': forms.Select(attrs={'class': 'form-select'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'price': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0',
                'step': '0.01',
            }),
            'order_number': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '1',
            }),
        }

    def __init__(
        self,
        *args,
        can_change_item=True,
        can_change_item_price=False,
        can_change_item_type=True,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if not can_change_item:
            self.fields['name'].disabled = True
            self.fields['order_number'].disabled = True
            self.fields['price'].disabled = not can_change_item_price
        if not can_change_item_type:
            self.fields.pop('item_type')


class ItemTypeListView(PermissionRequiredMixin, ListView):
    model = ItemType
    template_name = 'directory/item_type_list.html'
    context_object_name = 'item_types'
    permission_required = 'directory.view_itemtype'
    raise_exception = True

    def get_queryset(self):
        all_items = Item.objects.filter(item_type_id=OuterRef('pk'))
        nonzero_price_items = all_items.filter(price__isnull=False).exclude(price=0)

        return (
            ItemType.objects
            .annotate(
                has_items=Exists(all_items),
                has_nonzero_price_items=Exists(nonzero_price_items),
            )
            .filter(Q(is_product_group=True) | Q(has_nonzero_price_items=True))
            .order_by('is_product_group', 'order_number', 'name')
        )



class ItemTypeDetailView(PermissionRequiredMixin, ListView):
    model = Item
    template_name = 'directory/item_type_detail.html'
    context_object_name = 'items'
    permission_required = 'directory.view_itemtype'
    raise_exception = True
    paginate_by = 5

    def get_item_type(self):
        if not hasattr(self, 'item_type'):
            self.item_type = get_object_or_404(ItemType, pk=self.kwargs['pk'])
        return self.item_type

    def get_queryset(self):
        return (
            Item.objects
            .filter(item_type=self.get_item_type())
            .filter(price__isnull=False)
            .exclude(price=0)
            .select_related('item_type')
            .order_by('order_number', 'name')
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['item_type'] = self.get_item_type()
        return context


class ItemDetailView(PermissionRequiredMixin, TemplateView):
    template_name = 'directory/item_detail.html'
    permission_required = 'directory.view_item'
    raise_exception = True

    def dispatch(self, request, *args, **kwargs):
        self.item = get_object_or_404(
            Item.objects.select_related('item_type'),
            pk=kwargs['pk'],
        )
        self.origin_item_type_id = self.item.item_type_id
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        return self.render_page(
            request,
            self.get_form(request, instance=self.item),
        )

    def get_form(self, request, **kwargs):
        return ItemForm(
            can_change_item=request.user.has_perm('directory.change_item'),
            can_change_item_price=request.user.has_perm(
                'directory.change_item_price'
            ),
            can_change_item_type=request.user.has_perm(
                'directory.change_itemtype'
            ),
            **kwargs,
        )

    def get_item_list_url(self, request):
        list_url = reverse(
            'directory:item_type_detail',
            args=[self.origin_item_type_id],
        )
        page = request.GET.get('page')
        if page and page.isdecimal() and len(page) <= 9:
            return f'{list_url}?page={page}'
        return list_url

    def get_item_detail_url(self, request):
        detail_url = reverse('directory:item_detail', args=[self.item.pk])
        page = request.GET.get('page')
        if page and page.isdecimal() and len(page) <= 9:
            return f'{detail_url}?page={page}'
        return detail_url

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action')
        if action == 'save':
            if not (
                request.user.has_perm('directory.change_item')
                or request.user.has_perm('directory.change_item_price')
            ):
                raise PermissionDenied
            form = self.get_form(
                request,
                data=request.POST,
                instance=self.item,
            )
            if not form.is_valid():
                return self.render_page(request, form, status=400)
            form.save()
            messages.success(request, 'Позиция справочника изменена.')
            return redirect(self.get_item_list_url(request))

        if action == 'toggle_active':
            if not request.user.has_perm('directory.delete_item'):
                raise PermissionDenied
            self.item.is_active = not self.item.is_active
            self.item.save(update_fields=['is_active'])
            messages.success(
                request,
                'Позиция активирована.' if self.item.is_active else 'Позиция деактивирована.',
            )
            return redirect(self.get_item_detail_url(request))

        raise PermissionDenied

    def render_page(self, request, form, status=200):
        return render(
            request,
            self.template_name,
            {
                'item': self.item,
                'form': form,
                'item_list_url': self.get_item_list_url(request),
                'can_edit_item': (
                    request.user.has_perm('directory.change_item')
                    or request.user.has_perm('directory.change_item_price')
                ),
                'can_change_item': request.user.has_perm(
                    'directory.change_item'
                ),
                'can_change_item_type': request.user.has_perm(
                    'directory.change_itemtype'
                ),
            },
            status=status,
        )


class ItemTypeReorderView(PermissionRequiredMixin, View):
    permission_required = 'directory.change_itemtype'
    raise_exception = True

    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads(request.body)
            ordered_ids = [int(pk) for pk in payload.get('ids', [])]
        except (ValueError, TypeError, json.JSONDecodeError):
            return JsonResponse({'status': 'error', 'message': 'Некорректные данные'}, status=400)

        if not ordered_ids:
            return JsonResponse({'status': 'ok'})

        with transaction.atomic():
            items_qs = ItemType.objects.select_for_update().filter(
                pk__in=ordered_ids,
                is_product_group=True,
            )
            items_map = {item.pk: item for item in items_qs}

            to_update = []
            for index, pk in enumerate(ordered_ids, start=1):
                item = items_map.get(pk)
                if item and item.order_number != index:
                    item.order_number = index
                    to_update.append(item)

            if to_update:
                ItemType.objects.bulk_update(to_update, ['order_number'])

        return JsonResponse({'status': 'ok'})


class ItemReorderView(PermissionRequiredMixin, TemplateView):
    template_name = 'directory/item_reorder.html'
    permission_required = 'directory.change_item'
    raise_exception = True

    def dispatch(self, request, *args, **kwargs):
        self.item_type = get_object_or_404(ItemType, pk=kwargs['pk'])
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return (
            Item.objects
            .filter(item_type=self.item_type)
            .filter(price__isnull=False)
            .exclude(price=0)
            .order_by('order_number', 'name')
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['item_type'] = self.item_type
        context['items'] = self.get_queryset()
        return context

    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads(request.body)
            ordered_ids = [int(pk) for pk in payload.get('ids', [])]
        except (ValueError, TypeError, json.JSONDecodeError):
            return JsonResponse({'status': 'error', 'message': 'Некорректные данные'}, status=400)

        if not ordered_ids:
            return JsonResponse({'status': 'ok'})

        with transaction.atomic():
            items_qs = (
                Item.objects
                .select_for_update()
                .filter(
                    pk__in=ordered_ids,
                    item_type=self.item_type,
                    price__isnull=False,
                )
                .exclude(price=0)
            )
            items_map = {item.pk: item for item in items_qs}
            existing_numbers = sorted(
                item.order_number for item in items_map.values()
            )
            if len(existing_numbers) != len(set(existing_numbers)):
                existing_numbers = range(1, len(existing_numbers) + 1)

            ordered_items = []
            seen_ids = set()
            for pk in ordered_ids:
                item = items_map.get(pk)
                if item and pk not in seen_ids:
                    ordered_items.append(item)
                    seen_ids.add(pk)

            to_update = []
            for item, order_number in zip(ordered_items, existing_numbers):
                if item.order_number != order_number:
                    item.order_number = order_number
                    to_update.append(item)

            if to_update:
                Item.objects.bulk_update(to_update, ['order_number'])

        return JsonResponse({'status': 'ok'})