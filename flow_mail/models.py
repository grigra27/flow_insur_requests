"""Local business history. No transport credentials, SMTP work or attachment bytes."""
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from insurance_requests.forms import AVAILABLE_BRANCH_CHOICES


class Mapping(models.Model):
    """An approved cross-reference. A rename requires fresh approval."""
    active = models.BooleanField('Подтверждено', default=False)
    executor = models.SlugField('Исполнитель', default='polis')
    ref = models.PositiveBigIntegerField('Код в адресной книге')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, editable=False)
    approved_at = models.DateTimeField(auto_now=True)
    version = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        self.version = uuid.uuid4()
        self.full_clean()
        super().save(*args, **kwargs)


class CompanyMapping(Mapping):
    company = models.ForeignKey('summaries.InsuranceCompany', on_delete=models.PROTECT)
    approved_name = models.CharField(max_length=511, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['executor', 'company'], name='fm_company_once'),
            models.UniqueConstraint(fields=['executor', 'ref'], name='fm_company_ref_once'),
        ]
        verbose_name = 'соответствие СК для отправки'
        verbose_name_plural = 'Соответствия СК для отправки'

    def clean(self):
        if self.company_id and self.active and (self.company.is_other or not self.company.is_active):
            raise ValidationError('Выберите действующую страховую компанию.')

    def save(self, *args, **kwargs):
        self.approved_name = self.company.name + '\n' + self.company.display_name
        super().save(*args, **kwargs)


class BranchMapping(Mapping):
    branch = models.CharField('Филиал', max_length=255, choices=AVAILABLE_BRANCH_CHOICES)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['executor', 'branch'], name='fm_branch_once'),
            models.UniqueConstraint(fields=['executor', 'ref'], name='fm_branch_ref_once'),
        ]
        verbose_name = 'соответствие филиала для отправки'
        verbose_name_plural = 'Соответствия филиалов для отправки'


class UploadBatch(models.Model):
    """Short-lived receipts for a single signed editor context. Never stores file bytes."""
    id = models.UUIDField(primary_key=True)
    actor_id = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    claimed = models.BooleanField(default=False)
    receipts = models.JSONField(default=dict)


class Dispatch(models.Model):
    """One immutable approval. A changed composition requires a fresh UUID."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_id = models.PositiveBigIntegerField()
    origin_id = models.PositiveBigIntegerField(db_index=True)
    executor = models.SlugField()
    api_version = models.PositiveSmallIntegerField(default=1)
    mode = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True)
    expires_at = models.DateTimeField(null=True)
    key = models.UUIDField(default=uuid.uuid4, unique=True)
    revision = models.PositiveIntegerField(default=0)
    preview = models.JSONField(default=dict)
    state = models.CharField(max_length=24, default='draft')
    issue = models.CharField(max_length=80, blank=True)
    checked_at = models.DateTimeField(null=True)


class SavedEdit(models.Model):
    """Private recovery of typed text. Never consumed by a worker."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_id = models.PositiveBigIntegerField()
    origin_id = models.PositiveBigIntegerField()
    mode = models.CharField(max_length=20)
    item_ids = models.JSONField()
    fields = models.JSONField()
    saved_at = models.DateTimeField(auto_now_add=True)


class Letter(models.Model):
    KINDS = (
        ('quote', 'Запрос'), ('update', 'Изменение условий'), ('retry', 'Повтор после ошибки'),
        ('resend', 'Повторная отправка'), ('reminder', 'Напоминание'),
    )
    STATES = (
        ('draft', 'На проверке'), ('pending', 'Уточняем статус'), ('queued', 'В очереди'),
        ('sending', 'Отправляется'), ('accepted', 'Отправлено'), ('partial', 'Отправлено не всем'),
        ('failed', 'Не отправлено'), ('unknown', 'Нужна проверка'), ('expired', 'Истёк срок'),
        ('cancelled', 'Отменено'),
    )
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dispatch = models.ForeignKey(Dispatch, on_delete=models.PROTECT, related_name='letters')
    company = models.ForeignKey('summaries.InsuranceCompany', on_delete=models.PROTECT)
    company_name = models.CharField(max_length=255)
    kind = models.CharField(choices=KINDS, max_length=16)
    purpose = models.CharField(max_length=16)
    previous = models.ForeignKey('self', on_delete=models.PROTECT, null=True)
    content = models.JSONField()
    state = models.CharField(choices=STATES, max_length=20, default='draft', db_index=True)
    change_seq = models.BigIntegerField(default=-1)
    checked_at = models.DateTimeField(null=True)
    changed_at = models.DateTimeField(null=True)
    checked_reminder_at = models.DateTimeField(null=True)
    result = models.JSONField(default=dict)

    @property
    def recipient_names(self):
        """Older previews and letters may have only the address snapshot."""
        return self.content.get('recipient_names', {})


class Item(models.Model):
    # Keep the external ID even when the source application has been deleted.
    letter = models.ForeignKey(Letter, on_delete=models.PROTECT, related_name='items')
    request_id = models.PositiveBigIntegerField(db_index=True)
    position = models.PositiveIntegerField()
    request_revision = models.CharField(max_length=64)
    terms_revision = models.CharField(max_length=64)
    fields = models.JSONField()
    predecessor = models.UUIDField(null=True)
    event = models.CharField(max_length=100, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['letter', 'request_id'], name='fm_item_once'),
        ]


class Decision(models.Model):
    REASONS = (
        ('declined', 'Отказ'), ('excluded', 'Исключена'), ('irrelevant', 'Не относится'),
        ('agreed', 'Согласовано отдельно'), ('other', 'Другое'),
    )
    request_id = models.PositiveBigIntegerField(db_index=True)
    company = models.ForeignKey('summaries.InsuranceCompany', on_delete=models.PROTECT)
    terms_revision = models.CharField(max_length=64)
    opened_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True)
    actor_id = models.PositiveBigIntegerField(null=True)
    reason = models.CharField(max_length=32, choices=REASONS, blank=True)
    explanation = models.TextField(blank=True)
    letter = models.ForeignKey(Letter, on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['request_id', 'company'], condition=models.Q(closed_at=None),
                                    name='fm_open_decision_once'),
        ]


class ExternalMark(models.Model):
    request_id = models.PositiveBigIntegerField(db_index=True)
    actor_id = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    terms_revision = models.CharField(max_length=64)
