from django.db import models, transaction


class DocumentType(models.TextChoices):
    """Supported report types for Dropbox documents."""

    PRODUCT_REPORT = "product_report", "Товарная ведомость"
    CANDLE_REPORT = "candle_report", "Свечная ведомость"


class DocumentSyncState(models.Model):
    """Persist Dropbox synchronization settings and the latest sync outcome."""

    folder_path = models.CharField(
        max_length=512,
        unique=True,
        verbose_name="Путь к папке Dropbox",
        help_text="Путь к папке Dropbox для синхронизации.",
    )
    document_type = models.CharField(
        max_length=50,
        choices=DocumentType.choices,
        db_index=True,
        verbose_name="Тип документа",
        help_text="Тип отчета, связанный с этой папкой Dropbox.",
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name="Активна",
        help_text="Включена ли синхронизация этой папки Dropbox.",
    )
    cursor = models.TextField(
        null=True,
        blank=True,
        verbose_name="Курсор Dropbox",
        help_text="Курсор Dropbox ListFolder для инкрементальной синхронизации.",
    )
    last_synced_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Последняя успешная синхронизация",
        help_text="Дата и время последнего успешного завершения синхронизации.",
    )
    last_error = models.TextField(
        default="",
        blank=True,
        verbose_name="Последняя ошибка синхронизации",
        help_text="Описание последней ошибки синхронизации, если она возникла.",
    )

    class Meta:
        verbose_name = "Dropbox синхронизация"
        verbose_name_plural = "Документы: Dropbox"

    def __str__(self) -> str:
        return f"{self.get_document_type_display()}: {self.folder_path}"


class OcrIntegrationState(models.Model):
    """Persist Gemini OCR integration state and the latest processing outcome."""

    provider = models.CharField(
        max_length=50,
        unique=True,
        default="gemini",
        verbose_name="Провайдер OCR",
        help_text="Идентификатор сервиса распознавания (например, gemini).",
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name="Активна",
        help_text="Включено ли автоматическое распознавание документов.",
    )
    last_processed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Последнее успешное распознавание",
        help_text="Дата и время последнего успешного распознавания документа.",
    )
    last_error = models.TextField(
        default="",
        blank=True,
        verbose_name="Последняя ошибка распознавания",
        help_text="Описание последней системной ошибки интеграции, если она возникла.",
    )

    class Meta:
        verbose_name = "Gemini OCR интеграция"
        verbose_name_plural = "Документы: Gemini OCR"

    def __str__(self) -> str:
        return f"OCR ({self.provider})"


class IncomingDocument(models.Model):
    """Track Dropbox files downloaded for processing by the application."""

    class Status(models.TextChoices):
        DOWNLOADED = "downloaded", "Загружен"
        PROCESSING = "processing", "Обрабатывается"
        PROCESSED = "processed", "Обработан"
        ERROR = "error", "Ошибка"
        DELETED = "deleted", "Удален"

    document_type = models.CharField(
        max_length=50,
        choices=DocumentType.choices,
        db_index=True,
        verbose_name="Тип документа",
        help_text="Тип отчета, связанный с этим документом Dropbox.",
    )
    dropbox_file_id = models.CharField(
        max_length=255,
        unique=True,
        db_index=True,
        verbose_name="ID файла Dropbox",
        help_text="Уникальный идентификатор файла, присвоенный Dropbox.",
    )
    content_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="Хэш содержимого",
        help_text="Хэш SHA-256 содержимого, указанный Dropbox.",
    )
    original_name = models.CharField(
        max_length=255,
        db_index=True,
        verbose_name="Исходное имя файла",
        help_text="Исходное имя документа в Dropbox.",
    )
    dropbox_path = models.CharField(
        max_length=1024,
        verbose_name="Путь в Dropbox",
        help_text="Полный отображаемый путь к файлу в Dropbox.",
    )
    local_file = models.FileField(
        upload_to="dropbox/",
        max_length=1024,
        verbose_name="Локальный файл",
        help_text="Путь к загруженному файлу относительно MEDIA_ROOT.",
    )
    file_size = models.BigIntegerField(
        default=0,
        verbose_name="Размер файла",
        help_text="Размер загруженного файла в байтах.",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        db_index=True,
        default=Status.DOWNLOADED,
        verbose_name="Статус",
        help_text="Текущий статус загрузки и обработки документа.",
    )
    error_message = models.TextField(
        default="",
        blank=True,
        verbose_name="Текст ошибки",
        help_text="Описание ошибки обработки конкретного файла, если она возникла.",
    )
    ocr_claim_owner = models.CharField(
        max_length=36,
        null=True,
        blank=True,
        editable=False,
        verbose_name="Владелец lease OCR",
    )
    ocr_claim_until = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name="Истечение lease OCR",
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        verbose_name="Дата создания",
        help_text="Дата и время создания записи в UTC.",
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Входящий документ"
        verbose_name_plural = "Документы: Входящие"
        indexes = [
            models.Index(
                fields=["status", "-created_at"],
                name="incoming_doc_status_cr_idx",
            ),
        ]

    def __str__(self) -> str:
        return (f"[{self.get_document_type_display()}] {self.original_name}")


class ClusterNode(models.Model):
    class Role(models.TextChoices):
        INTERNAL = "INTERNAL", "Внутренний"
        EXTERNAL = "EXTERNAL", "Внешний"

    node_host = models.CharField(
        max_length=255,
        unique=True,
        verbose_name="Технический домен узла",
    )
    role = models.CharField(
        max_length=16,
        choices=Role.choices,
        default=Role.EXTERNAL,
        verbose_name="Сетевая роль",
    )
    weight = models.IntegerField(
        default=10,
        verbose_name="Вес (Приоритет)",
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name="Активен",
    )
    force_override = models.BooleanField(
        default=False,
        verbose_name="Принудительный выбор",
    )
    last_seen = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Последний отклик",
    )
    visible_external = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Доступные внешние узлы",
    )

    class Meta:
        verbose_name = "Узел кластера"
        verbose_name_plural = "Кластер: Узлы"
        ordering = ["-force_override", "-weight", "node_host"]

    def __str__(self):
        return self.node_host

    def save(self, *args, **kwargs):
        with transaction.atomic():
            super().save(*args, **kwargs)
            if self.force_override:
                (
                    ClusterNode.objects
                    .exclude(pk=self.pk)
                    .filter(force_override=True)
                    .update(force_override=False)
                )


class ClusterState(models.Model):
    id = models.IntegerField(
        primary_key=True,
        default=1,
        verbose_name="Идентификатор",
    )
    last_valid_external = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Последние подтвержденные внешние узлы",
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="Время обновления состояния",
    )

    class Meta:
        verbose_name = "Состояние кластера"
        verbose_name_plural = "Кластер: Состояние"

    def __str__(self):
        return f"Состояние кластера (id={self.pk})"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class DnsSwitchLog(models.Model):
    class Reason(models.TextChoices):
        AUTO_SWITCH = "AUTO_SWITCH", "Автопереключение"
        FORCE_OVERRIDE = "FORCE_OVERRIDE", "Принудительный выбор"
        DYNAMIC_IP_CHANGED = "DYNAMIC_IP_CHANGED", "Смена динамического IP"

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Дата и время переключения",
    )
    initiator_host = models.CharField(
        max_length=255,
        verbose_name="Узел-инициатор",
    )
    target_host = models.CharField(
        max_length=255,
        verbose_name="Целевой узел",
    )
    resolved_ip = models.GenericIPAddressField(
        protocol="IPv4",
        verbose_name="Назначенный IP-адрес",
    )
    reason = models.CharField(
        max_length=32,
        choices=Reason.choices,
        verbose_name="Причина переключения",
    )

    class Meta:
        verbose_name = "Журнал переключений DNS"
        verbose_name_plural = "Кластер: Журнал"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["-created_at", "-id"],
                name="dns_log_created_id_idx",
            ),
        ]

    def __str__(self):
        return f"{self.initiator_host} -> {self.target_host}"
