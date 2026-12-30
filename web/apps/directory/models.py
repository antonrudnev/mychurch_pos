from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.aggregates import Max
from django.utils.text import slugify


class ItemType(models.Model):
    """Таблица типов номенклатуры (например: Товар, Таинство, Записка, Пожертвование)"""
    name = models.CharField(
        max_length=100,
        unique=True,
        verbose_name="Название категории"
    )
    handle = models.SlugField(
        max_length=100,
        unique=True,
        verbose_name="Дескриптор",
        help_text="Системный идентификатор. Изменение параметра может нарушить логику обработки данных.",
    )
    is_product_group = models.BooleanField(
        default=False, 
        verbose_name="Товарная группа",
        help_text="Категория образует группу ''Товары''"
    )
    is_open_list = models.BooleanField(
        default=False, 
        verbose_name="Открытый список",
        help_text="Является свободно дополняемым списком"
    )
    order_number = models.PositiveIntegerField(
        default=1, 
        validators=[MinValueValidator(1)],
        verbose_name="Порядок сортировки"
    )

    class Meta:
        verbose_name = "Категория номенклатуры"
        verbose_name_plural = "Категории номенклатуры"
        ordering = ('is_product_group', 'order_number', 'name')

    def save(self, *args, **kwargs):
        if not self.pk and self.order_number == 1:
            max_order = ItemType.objects.aggregate(max_val=Max('order_number'))['max_val']
            if max_order is not None:
                self.order_number = max_order + 1
                
        super().save(*args, **kwargs)
    
    def __str__(self):
        return self.name


class Item(models.Model):
    """Единый реестр товаров и услуг церковной лавки"""
    item_type = models.ForeignKey(
        ItemType, 
        on_delete=models.PROTECT, 
        related_name='items', 
        verbose_name="Категория"
    )
    name = models.CharField(
        max_length=255,
        verbose_name="Название"
    )
    handle = models.SlugField(
        max_length=100,
        unique=True,
        verbose_name="Дескриптор",
        help_text="Системный идентификатор. Изменение параметра может нарушить логику обработки данных.",
    )
    price = models.DecimalField(
        max_digits=10, 
        decimal_places=2, 
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.00'))],
        verbose_name="Цена / Рекомендуемый взнос",
        help_text="Оставьте пустым, если цена не предусмотрена"
    )
    is_active = models.BooleanField(
        default=True, 
        verbose_name="Активен",
        help_text="Данный товар/услуга доступна для продажи"
    )
    order_number = models.PositiveIntegerField(
            default=1, 
            validators=[MinValueValidator(1)],
            verbose_name="Порядок сортировки"
    )

    class Meta:
        verbose_name = "Позиция реестра"
        verbose_name_plural = "Реестр товаров и услуг"
        ordering = ('item_type__name', 'order_number', 'name')
        indexes = [
            models.Index(
                fields=["item_type", "is_active"],
                name="item_type_active_idx",
            ),
            models.Index(
                fields=["item_type", "order_number", "name"],
                name="item_type_order_name_idx",
            ),
        ]

        permissions = [
            ("change_item_price", f"Can change {verbose_name} price"),
        ]

    def save(self, *args, **kwargs):
        if not self.handle:
            base_handle = slugify(self.name, allow_unicode=True)[:100] or 'item'
            self.handle = base_handle
            suffix = 2
            while (
                Item.objects.filter(handle=self.handle)
                .exclude(pk=self.pk)
                .exists()
            ):
                suffix_text = f'-{suffix}'
                self.handle = (
                    f'{base_handle[:100 - len(suffix_text)]}{suffix_text}'
                )
                suffix += 1
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = set(kwargs['update_fields']) | {'handle'}

        if not self.pk and self.order_number == 1:
            max_order = Item.objects.aggregate(max_val=Max('order_number'))['max_val']
            if max_order is not None:
                self.order_number = max_order + 1
                
        super().save(*args, **kwargs)
        
    def __str__(self):
        price = "" if self.price is None else f"({self.price} руб.)" if self.price > 0 else "(Сумма по запросу)"
        return f"[{self.item_type.name}] {self.name} {price}"