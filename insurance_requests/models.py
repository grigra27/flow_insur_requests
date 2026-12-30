from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator
from django.contrib.auth.models import User
from django.utils import timezone
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Dict, Any
import calendar
import json
import pytz

from core.business_time import response_deadline
from core.constants import ALLIANCE_LEASING_NAME

from .object_catalog import OBJECT_CLASSES, classify_request
from .seized import requests_vehicle_term, seized_dfa_number, without_dfa_suffix


class RiskRequestMode(models.TextChoices):
    AUTO = 'auto', 'Автоматически'
    REQUIRED = 'required', 'Запросить'
    DISABLED = 'disabled', 'Не запрашивать'


class InsuranceRequest(models.Model):
    """Модель страховой заявки"""

    PLEDGE_OWNER_KEY = 'pledge_owner_name'
    NULLABLE_TEXT_FIELDS = ('legal_address', 'postal_address', 'business_activity', 'guard_conditions')
    
    STATUS_CHOICES = [
        ('uploaded', 'Загружено'),
        ('email_generated', 'Письмо сгенерировано'),
        ('emails_sent', 'Письма отправлены'),
    ]
    
    INSURANCE_TYPE_CHOICES = [
        ('КАСКО', 'КАСКО'),
        ('страхование спецтехники', 'страхование спецтехники'),
        ('страхование имущества', 'страхование имущества'),
        ('другое', 'другое'),
    ]

    # Короткие подписи типа для списков заявок, сводов и сделок.
    SHORT_INSURANCE_TYPE_LABELS = {
        'КАСКО': 'КАСКО',
        'страхование спецтехники': 'Спецтехника',
        'страхование имущества': 'Имущество',
        'другое': 'Другое',
    }
    
    INSURANCE_PERIOD_CHOICES = [
        ('1 год', '1 год'),
        ('на весь срок лизинга', 'на весь срок лизинга'),
    ]
    
    FRANCHISE_TYPE_CHOICES = [
        ('none', 'Без франшизы'),
        ('with_franchise', 'Только с франшизой'),
        ('both_variants', 'Оба варианта'),
    ]

    FRANCHISE_UNIT_CHOICES = [
        ('rub', 'руб.'),
        ('percent', '% от страховой суммы'),
    ]
    
    DEAL_STATUS_CHOICES = [
        ('new', 'Новая сделка'),
        ('prolongation', 'Пролонгация'),
    ]

    OBJECT_CONDITION_CHOICES = [
        ('new', 'Новое'),
        ('used', 'Б/у'),
    ]

    ACQUISITION_COST_CURRENCY_CHOICES = [
        ('RUB', 'Рубли'),
        ('USD', 'Доллары США'),
        ('EUR', 'Евро'),
    ]

    INSURED_PARTY_CHOICES = [
        ('lessor', 'Лизингодатель'),
        ('lessee', 'Лизингополучатель'),
    ]

    INSURED_SUM_TYPE_CHOICES = [
        ('aggregate', 'Агрегатная'),
        ('non_aggregate', 'Неагрегатная'),
    ]

    PROPERTY_LOCATION_RIGHT_HOLDER_CHOICES = [
        ('lessee_owner', 'Собственность лизингополучателя'),
        ('third_party_owner', 'Стороннее лицо'),
    ]

    PREMIUM_FREQUENCY_CHOICES = [
        ('single', 'Единовременно'),
        ('quarterly', 'Поквартально'),
        ('biannual', '2 раза в год'),
        ('annual', 'Ежегодно'),
    ]
    
    # Основные поля
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата обновления')
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name='Создал', null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='uploaded', verbose_name='Статус')
    
    # Данные из Excel файла
    client_name = models.CharField(max_length=255, verbose_name='Имя клиента')
    inn = models.CharField(max_length=12, verbose_name='ИНН клиента')
    insurance_type = models.CharField(
        max_length=100, 
        choices=INSURANCE_TYPE_CHOICES,
        default='КАСКО', 
        verbose_name='Тип страхования'
    )
    insurance_period = models.CharField(
        max_length=50, 
        choices=INSURANCE_PERIOD_CHOICES,
        blank=True,
        verbose_name='Срок страхования'
    )
    # Архив загрузчика V1 (до 2026-06-10): не читается и не пишется — данные перенесены в
    # object_description / condition командой migrate_legacy_object_fields (фаза D, backlog.md п. 1)
    vehicle_info = models.TextField(blank=True, verbose_name='Предмет лизинга (архив V1, не используется)')
    dfa_number = models.CharField(max_length=100, blank=True, verbose_name='Номер ДФА')
    branch = models.CharField(max_length=255, blank=True, verbose_name='Филиал')
    
    # Дополнительные параметры
    franchise_type = models.CharField(
        max_length=20,
        choices=FRANCHISE_TYPE_CHOICES,
        default='none',
        verbose_name='Тип франшизы'
    )
    franchise_amounts = models.JSONField(
        default=list,
        blank=True,
        verbose_name='Размеры франшизы',
        help_text='Варианты размера франшизы (числа строками, например ["30000", "50000"]); '
                  'единица — см. «Единица франшизы»',
    )
    franchise_unit = models.CharField(
        max_length=10,
        choices=FRANCHISE_UNIT_CHOICES,
        default='rub',
        blank=True,
        verbose_name='Единица франшизы',
    )
    has_installment = models.BooleanField(default=False, verbose_name='Требуется рассрочка')
    has_autostart = models.BooleanField(default=False, verbose_name='Есть автозапуск')
    has_casco_ce = models.BooleanField(default=False, verbose_name='КАСКО кат. C/E')
    has_transportation = models.BooleanField(default=False, verbose_name='Требуется перевозка')
    transportation_departure = models.CharField(
        max_length=500,
        blank=True,
        verbose_name='Пункт отправления (перевозка)',
    )
    transportation_destination = models.CharField(
        max_length=500,
        blank=True,
        verbose_name='Пункт назначения (перевозка)',
    )
    transportation_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='Срок перевозки, дней',
    )
    has_construction_work = models.BooleanField(default=False, verbose_name='Требуется СМР')
    response_deadline = models.DateTimeField(null=True, blank=True, verbose_name='Срок ответа')

    rnpk_request_mode = models.CharField(
        max_length=10,
        choices=RiskRequestMode.choices,
        default=RiskRequestMode.AUTO,
        verbose_name='Риски РНПК',
        help_text='Нужно ли запрашивать у страховщика информацию о рисках РНПК',
    )
    osvr_request_mode = models.CharField(
        max_length=10,
        choices=RiskRequestMode.choices,
        default=RiskRequestMode.AUTO,
        verbose_name='Риски ОСВР',
        help_text='Нужно ли запрашивать у страховщика информацию о рисках ОСВР',
    )
    
    # Сгенерированное письмо
    email_subject = models.CharField(max_length=255, blank=True, verbose_name='Тема письма')
    email_body = models.TextField(blank=True, verbose_name='Текст письма')
    
    # Дополнительные данные в JSON формате
    additional_data = models.JSONField(default=dict, blank=True, verbose_name='Дополнительные данные')

    # Денормализованный счётчик ручных правок оператора относительно
    # распознанного парсером (для бейджей в списке и аналитики без разбора
    # JSON). Заполняется при создании заявки из V2-превью; для V1 и
    # исторических заявок остаётся 0.
    manual_edits_count = models.PositiveIntegerField(
        default=0,
        db_index=True,
        verbose_name='Ручных правок оператора',
        help_text='Сколько полей оператор изменил относительно распознанного из Excel'
    )

    # Денормализованная уверенность парсера (0..1) на момент создания —
    # для аналитики динамики качества распознавания без разбора JSON.
    # NULL для V1 и исторических заявок.
    parser_confidence = models.FloatField(
        null=True,
        blank=True,
        verbose_name='Уверенность парсера',
        help_text='Уверенность распознавания парсером V2 на момент создания (0..1)'
    )
    
    notes = models.TextField(blank=True, verbose_name='Внутреннее примечание')
    insurer_note = models.TextField(
        blank=True, default='', db_default='', max_length=2000,
        verbose_name='Примечание для страховой компании',
        help_text='Войдёт в текст письма и PDF-заявку для страховщика.',
    )
    
    # Дополнительные параметры КАСКО/спецтехника
    key_completeness = models.CharField(
        max_length=255, 
        blank=True, 
        verbose_name='Комплектность ключей'
    )
    pts_psm = models.CharField(
        max_length=255, 
        blank=True, 
        verbose_name='ПТС/ПСМ'
    )
    creditor_bank = models.CharField(
        max_length=255, 
        blank=True, 
        verbose_name='Банк-кредитор'
    )
    usage_purposes = models.TextField(
        blank=True, 
        verbose_name='Цели использования'
    )
    telematics_complex = models.TextField(
        blank=True, 
        verbose_name='Телематический комплекс'
    )
    anti_theft_systems = models.TextField(
        blank=True,
        verbose_name='Противоугонные системы',
        help_text='Сигнализация, иммобилайзер, механические и спутниковые системы — из блока бланка '
                  '«Противоугонные системы и оборудование»',
    )
    
    # Дополнительные параметры для страхования имущества
    insurance_territory = models.TextField(
        blank=True, 
        verbose_name='Территория страхования'
    )
    
    # Год выпуска предмета лизинга (для КАСКО/спецтехника)
    manufacturing_year = models.CharField(
        max_length=255,
        blank=True,
        verbose_name='Год выпуска'
    )

    # Статус имущества предмета лизинга (для КАСКО/спецтехника)
    # Архив V1 — см. vehicle_info
    asset_status = models.CharField(
        max_length=255,
        blank=True,
        verbose_name='Статус имущества (архив V1, не используется)'
    )
    
    # ФИО Менеджера
    manager_name = models.CharField(
        max_length=255,
        blank=True,
        verbose_name='ФИО Менеджера'
    )
    
    # Статус сделки
    deal_status = models.CharField(
        max_length=20,
        choices=DEAL_STATUS_CHOICES,
        default='new',
        verbose_name='Статус сделки'
    )

    # Партия (для V2-splitting: один Excel с N объектами → N заявок-сестёр).
    # V1 и исторические заявки оставляют эти поля пустыми и отображаются как раньше.
    source_batch_id = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name='ID партии',
        help_text='Общий идентификатор партии для заявок, созданных из одного Excel-файла'
    )
    item_no = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='Номер объекта в партии'
    )
    item_count = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='Всего объектов в партии'
    )

    # Поля объекта страхования (для V2; V1 их не заполняет — данные слипшейся
    # строкой остаются в vehicle_info / manufacturing_year / asset_status).
    brand = models.CharField(
        max_length=128, blank=True, null=True, verbose_name='Марка'
    )
    model = models.CharField(
        max_length=255, blank=True, null=True, verbose_name='Модель'
    )
    condition = models.CharField(
        max_length=10,
        choices=OBJECT_CONDITION_CHOICES,
        blank=True,
        null=True,
        verbose_name='Состояние объекта',
    )
    equipment_type = models.CharField(
        max_length=128, blank=True, null=True, verbose_name='Тип/категория техники'
    )
    power_or_capacity = models.CharField(
        max_length=64, blank=True, null=True, verbose_name='Мощность/производительность'
    )
    acquisition_cost_value = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        blank=True,
        null=True,
        verbose_name='Стоимость на момент приобретения',
    )
    # Справочник техники (docs/improvement_plans/tariffs_analytics_2026_09.md, шаг 1): считается из
    # описания объекта при сохранении (insurance_requests.object_catalog), вручную не редактируется.
    object_brand = models.CharField(
        max_length=64, blank=True, default='', db_index=True, verbose_name='Марка (справочник)',
        help_text='Марка по справочнику техники из описания объекта; пусто — марка не узнана',
    )
    object_class = models.CharField(
        max_length=16, blank=True, default='', db_index=True, verbose_name='Класс объекта',
        choices=OBJECT_CLASSES,
        help_text='Класс техники по справочнику: легковые, LCV, грузовые, прицепы, автобусы, спецтехника, имущество',
    )
    machine_kind = models.CharField(
        max_length=64, blank=True, default='', verbose_name='Вид машины',
        help_text='Для спецтехники: экскаватор, кран, каток и т. п. (справочник техники)',
    )
    acquisition_cost_currency = models.CharField(
        max_length=3,
        choices=ACQUISITION_COST_CURRENCY_CHOICES,
        blank=True,
        null=True,
        verbose_name='Валюта стоимости',
    )
    object_description = models.TextField(
        blank=True,
        verbose_name='Описание объекта (исходное)',
    )
    source_object_count = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        verbose_name='Количество одинаковых объектов',
        help_text='Сколько полностью одинаковых строк объекта из исходной Excel-заявки представляет эта заявка',
    )

    # Реквизиты страхователя (для V2; V1 их не заполняет — данные приходят
    # из шапки лизинговой заявки). ОГРН/КПП сюда НЕ добавляем — в Excel заявки
    # они системно отсутствуют, см. docs/improvement_plans/json_schema_v2.md.
    legal_address = models.TextField(
        blank=True, null=True, verbose_name='Юридический адрес'
    )
    postal_address = models.TextField(
        blank=True, null=True, verbose_name='Почтовый адрес'
    )
    business_activity = models.TextField(
        blank=True, null=True, verbose_name='Основной вид деятельности'
    )
    birth_date = models.DateField(
        blank=True, null=True, verbose_name='Дата рождения (для ИП)'
    )
    submission_date = models.DateField(
        blank=True, null=True, verbose_name='Дата подачи заявки'
    )
    # Срок договора лизинга из блока бланка «Сроки действия договора лизинга» (2026-10-02):
    # страховщику нужно понимать, на сколько лет считать «на весь срок лизинга».
    lease_start_date = models.DateField(
        blank=True, null=True, verbose_name='Дата начала договора лизинга'
    )
    lease_end_date = models.DateField(
        blank=True, null=True, verbose_name='Дата окончания договора лизинга'
    )

    # Параметры сделки и страхования (для V2; V1 их не заполняет).
    # Поля contract_*, period_*, indemnity_basis из исходного плана не добавлены:
    # в Excel заявки от лизинга конкретных дат лизинга/периода страхования нет,
    # а indemnity_basis отсутствует (0/30 hits в мини-аудите).
    # Подробнее в docs/improvement_plans/json_schema_v2.md.
    insured_party = models.CharField(
        max_length=10,
        choices=INSURED_PARTY_CHOICES,
        blank=True,
        null=True,
        verbose_name='Страхователь',
    )
    property_kind_version = models.PositiveBigIntegerField(default=0, db_default=0, editable=False)
    is_seized_property = models.BooleanField(default=False, db_default=False, verbose_name='Изъятое имущество')
    is_attachment_equipment = models.BooleanField(
        default=False, db_default=False, verbose_name='Навесное оборудование спецтехники',
        help_text='Используется, если имущество необходимо страховать по правилам страхования навесного оборудования спецтехники.',
    )
    is_pledged_property = models.BooleanField(default=False, verbose_name='Залоговое имущество')
    request_insurance_sum_from_insurers = models.BooleanField(
        default=False, verbose_name='Запросить страховую сумму у страховщиков',
    )
    insured_sum_type = models.CharField(
        max_length=15,
        choices=INSURED_SUM_TYPE_CHOICES,
        blank=True,
        null=True,
        verbose_name='Тип страховой суммы',
    )
    guard_conditions = models.TextField(
        blank=True,
        null=True,
        verbose_name='Условия охраны/хранения',
    )
    property_location_right_holder = models.CharField(
        max_length=20,
        choices=PROPERTY_LOCATION_RIGHT_HOLDER_CHOICES,
        blank=True,
        null=True,
        verbose_name='Правообладатель места расположения',
        help_text='Для страхования имущества',
    )
    premium_frequency = models.CharField(
        max_length=10,
        choices=PREMIUM_FREQUENCY_CHOICES,
        blank=True,
        null=True,
        verbose_name='Частота уплаты премии',
    )

    class Meta:
        verbose_name = 'Страховая заявка'
        verbose_name_plural = 'Страховые заявки'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['created_by', 'created_at']),
            models.Index(fields=['created_at']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(is_attachment_equipment=False) | models.Q(insurance_type='страхование имущества'),
                name='request_attachment_equipment_requires_property',
                violation_error_message='Навесное оборудование выбирается для вида «страхование имущества».',
            ),
            models.CheckConstraint(
                condition=~(models.Q(is_seized_property=True) & models.Q(is_pledged_property=True)),
                name='request_exclusive_property_kind',
                violation_error_message='Выберите только один вид имущества: изъятое или залоговое.',
            ),
        ]
    
    @property
    def insurance_type_for_documents(self):
        if self.is_attachment_equipment:
            return 'страхование навесного оборудования спецтехники'
        return self.insurance_type

    @property
    def ordinary_lessor_policyholder(self):
        if self.insured_party == 'lessor' and not (self.is_pledged_property or self.is_seized_property):
            return ALLIANCE_LEASING_NAME
        return ''

    @property
    def dfa_number_for_display(self):
        if self.is_seized_property:
            return without_dfa_suffix(self.dfa_number)
        return self.dfa_number or ''

    @property
    def dfa_display(self):
        base = self.dfa_number_for_display
        if not base.strip() or base == 'Номер ДФА не указан':
            base = f"#{self.id}"
        if self.is_pledged_property:
            return f'Залог к ДФА {base}'
        if self.is_seized_property:
            return seized_dfa_number(base)
        return base

    @property
    def requests_autostart(self):
        return requests_vehicle_term(self, 'has_autostart')

    @property
    def requests_casco_ce(self):
        return requests_vehicle_term(self, 'has_casco_ce')

    @property
    def pledge_beneficiary(self):
        return ALLIANCE_LEASING_NAME

    @property
    def pledge_owner_override(self):
        return (self.additional_data or {}).get(self.PLEDGE_OWNER_KEY, '')

    @property
    def pledge_owner(self):
        return self.pledge_owner_override or self.client_name

    @property
    def pledge_policyholder(self):
        return self.pledge_beneficiary if self.insured_party == 'lessor' else self.client_name

    @property
    def pledge_terms(self):
        if not self.is_pledged_property:
            return False
        return {
            'dfa': self.dfa_number,
            'client': self.client_name,
            'owner': self.pledge_owner,
            'insured_party': self.insured_party or 'lessee',
            'request_sum': self.request_insurance_sum_from_insurers,
            'period': self.insurance_period or '',
            'lease_term': self.lease_term_display,
        }

    def get_display_name(self):
        """Добавляет номер объекта партии к отображаемому обозначению ДФА."""
        return self._with_batch_position(self.dfa_display)

    def get_badged_display_name(self):
        """Заголовок рядом с бейджем изъятого имущества."""
        if not self.is_seized_property:
            return self.get_display_name()
        number = self.dfa_number_for_display
        base = number if number and number != 'Номер ДФА не указан' else f'#{self.pk}'
        return self._with_batch_position(base)

    def _with_batch_position(self, base):
        if self.item_count and self.item_count > 1 and self.item_no:
            return f"{base} / объект {self.item_no} из {self.item_count}"
        return base

    @property
    def parser_v2_data(self):
        """Возвращает технический блок Parser V2 из additional_data."""
        if isinstance(self.additional_data, dict):
            parser_data = self.additional_data.get('parser_v2')
            if isinstance(parser_data, dict):
                return parser_data
        return {}

    @property
    def is_parser_v2(self):
        """True для заявок, созданных новым парсером."""
        if not isinstance(self.additional_data, dict):
            return False
        return (
            self.additional_data.get('parser_version') == 'v2'
            or bool(self.additional_data.get('parser_v2'))
        )

    @property
    def parser_v2_warning_count(self):
        warnings = self.parser_v2_data.get('warnings', [])
        return len(warnings) if isinstance(warnings, list) else 0

    @property
    def parser_v2_confidence_percent(self):
        confidence = self.parser_v2_data.get('confidence')
        try:
            return int(round(float(confidence) * 100))
        except (TypeError, ValueError):
            return None

    @property
    def parser_v2_source_file_name(self):
        return self.parser_v2_data.get('source_file_name', '')

    @property
    def parser_v2_tracking(self):
        """Блок ручных правок оператора (tracking) из parser_v2."""
        tracking = self.parser_v2_data.get('tracking')
        return tracking if isinstance(tracking, dict) else {}

    @property
    def parser_v2_field_edits(self):
        """Правки общих полей заявки (одинаковы для всех сестёр партии)."""
        edits = self.parser_v2_tracking.get('field_edits')
        return edits if isinstance(edits, list) else []

    @property
    def parser_v2_object_edits(self):
        """Правки объектных полей именно этой заявки (по её позиции в партии).

        object_edits хранится одинаково на каждой сестре как список по
        позициям; позиция = item_no (1-based). Для одиночных заявок
        item_no пуст — берётся первый (единственный) объект.
        """
        all_object_edits = self.parser_v2_tracking.get('object_edits')
        if not isinstance(all_object_edits, list) or not all_object_edits:
            return []
        position = (self.item_no or 1) - 1
        if 0 <= position < len(all_object_edits):
            edits = all_object_edits[position]
            return edits if isinstance(edits, list) else []
        return []

    @property
    def parser_v2_all_edits(self):
        """Все ручные правки этой заявки: общие + объектные."""
        return list(self.parser_v2_field_edits) + list(self.parser_v2_object_edits)

    @property
    def parser_v2_edit_count(self):
        return len(self.parser_v2_field_edits) + len(self.parser_v2_object_edits)

    @property
    def parser_v2_has_original_snapshot(self):
        """True, если сохранён полный снимок распознанных данных («до»).

        Заявки, созданные до внедрения трекинга, его не имеют — страница
        сравнения для них показывает соответствующее уведомление.
        """
        return bool(self.parser_v2_data.get('original_data'))

    @property
    def parser_v2_object_original(self):
        """«Before»-снимок объекта именно этой заявки (по позиции в партии)."""
        originals = self.parser_v2_tracking.get('object_originals')
        if not isinstance(originals, list) or not originals:
            return {}
        position = (self.item_no or 1) - 1
        if 0 <= position < len(originals):
            obj = originals[position]
            return obj if isinstance(obj, dict) else {}
        return {}

    # Изменения в первые секунды после создания (статусные сейвы V2-флоу,
    # сохранение в одной транзакции) — это не «правки после создания»,
    # а хвост самого создания. Отсекаем их по тому же принципу, что и
    # edited_after_create в аналитике.
    _POST_CREATE_EPSILON = timedelta(seconds=5)

    @staticmethod
    def _user_display_name(user):
        """Фамилия Имя пользователя; username — только как запасной вариант."""
        if user is None:
            return ''
        full = f"{(user.last_name or '').strip()} {(user.first_name or '').strip()}".strip()
        return full or user.username

    def parser_v2_post_creation_changes(self):
        """Поля, изменённые ПОСЛЕ создания заявки (точка 3 vs точка 2).

        Источник — журнал django-easy-audit (CRUDEvent, UPDATE). Возвращает
        ``{field_name: {'by': username, 'at': datetime}}`` с самым свежим
        изменением по каждому полю. Пусто для несохранённых записей и когда
        audit недоступен (graceful degradation: текущее значение всё равно
        показывается, просто без подсветки «изменено после создания»).
        """
        if not self.pk:
            return {}
        try:
            from easyaudit.models import CRUDEvent
            from django.contrib.contenttypes.models import ContentType
        except Exception:  # noqa: BLE001
            return {}
        try:
            ct = ContentType.objects.get_for_model(InsuranceRequest)
            cutoff = None
            if self.created_at:
                cutoff = self.created_at + self._POST_CREATE_EPSILON
            events = (
                CRUDEvent.objects
                .filter(content_type=ct, object_id=str(self.pk), event_type=CRUDEvent.UPDATE)
                .select_related('user')
                .order_by('-datetime')
            )
            changes: Dict[str, Any] = {}
            for evt in events:
                if cutoff and evt.datetime and evt.datetime <= cutoff:
                    continue
                try:
                    delta = json.loads(evt.changed_fields) if evt.changed_fields else {}
                except (TypeError, ValueError):
                    continue
                if not isinstance(delta, dict):
                    continue
                editor = self._user_display_name(evt.user) if evt.user_id else ''
                for field_name in delta:
                    if field_name in {'updated_at', 'status'} or field_name in changes:
                        continue
                    changes[field_name] = {'by': editor, 'at': evt.datetime}
            return changes
        except Exception:  # noqa: BLE001
            return {}

    @property
    def parser_v2_post_creation_count(self):
        """Сколько отслеживаемых полей правили после создания (для бейджа)."""
        from .edit_tracking import get_scalar_field_meta, get_object_field_meta
        tracked = set(get_scalar_field_meta()) | set(get_object_field_meta())
        return sum(1 for f in self.parser_v2_post_creation_changes() if f in tracked)

    @classmethod
    def post_creation_counts_for(cls, requests):
        """Батч-подсчёт правок после создания: {request_id: число полей}.

        Один запрос к CRUDEvent на весь список (без N+1) — для бейджа в списке
        заявок. Считаются уникальные отслеживаемые поля, изменённые после
        создания (хвост создания в пределах эпсилона отсекается).
        """
        items = [r for r in requests if getattr(r, 'pk', None)]
        if not items:
            return {}
        try:
            from easyaudit.models import CRUDEvent
            from django.contrib.contenttypes.models import ContentType
        except Exception:  # noqa: BLE001
            return {}
        from .edit_tracking import get_scalar_field_meta, get_object_field_meta
        tracked = set(get_scalar_field_meta()) | set(get_object_field_meta())
        created_map = {str(r.pk): r.created_at for r in items}
        try:
            ct = ContentType.objects.get_for_model(cls)
            events = CRUDEvent.objects.filter(
                content_type=ct, event_type=CRUDEvent.UPDATE,
                object_id__in=list(created_map.keys()),
            ).values('object_id', 'changed_fields', 'datetime')
            per_request = {}
            for evt in events:
                oid = evt['object_id']
                created = created_map.get(oid)
                edt = evt['datetime']
                if created and edt and edt <= created + cls._POST_CREATE_EPSILON:
                    continue
                try:
                    delta = json.loads(evt['changed_fields']) if evt['changed_fields'] else {}
                except (TypeError, ValueError):
                    continue
                if not isinstance(delta, dict):
                    continue
                fields = per_request.setdefault(oid, set())
                for field_name in delta:
                    if field_name in {'updated_at', 'status'} or field_name not in tracked:
                        continue
                    fields.add(field_name)
            return {int(oid): len(fields) for oid, fields in per_request.items() if fields}
        except Exception:  # noqa: BLE001
            return {}

    def _enrich_with_current(self, rows, meta):
        """Дополнить строки сравнения текущим значением модели (точка 3).

        К строкам «распознано (1) / оператор при создании (2)» добавляет:
        current — текущее значение поля; changed_after_create — менялось ли
        оно после создания (из CRUDEvent); changed_by / changed_at — кто и
        когда внёс последнюю такую правку.
        """
        from .edit_tracking import current_display_value
        post_changes = self.parser_v2_post_creation_changes()
        for row in rows:
            name = row['field']
            row['current'] = current_display_value(name, getattr(self, name, None), meta)
            change = post_changes.get(name)
            row['changed_after_create'] = change is not None
            row['changed_by'] = change['by'] if change else ''
            row['changed_at'] = change['at'] if change else None
        return rows

    def parser_v2_scalar_comparison(self):
        """Строки сравнения общих полей «распознано / при создании / текущее»."""
        from .edit_tracking import scalar_comparison_rows, get_scalar_field_meta
        original = self.parser_v2_data.get('original_data') or {}
        rows = scalar_comparison_rows(
            original, self.parser_v2_field_edits, bool(self.parser_v2_object_original)
        )
        return self._enrich_with_current(rows, get_scalar_field_meta())

    def parser_v2_object_comparison(self):
        """Строки сравнения объектных полей «распознано / при создании / текущее»."""
        from .edit_tracking import object_comparison_rows, get_object_field_meta
        original = self.parser_v2_object_original
        if not original:
            return []
        rows = object_comparison_rows(original, self.parser_v2_object_edits)
        return self._enrich_with_current(rows, get_object_field_meta())

    @property
    def list_premium_frequency_display(self):
        """List view only: show within-year frequencies, hide single/annual noise."""
        if self.premium_frequency in {'quarterly', 'biannual'}:
            return self.get_premium_frequency_display()
        return ''

    @property
    def short_type_label(self):
        """Короткая подпись типа страхования для строк списков."""
        return self.SHORT_INSURANCE_TYPE_LABELS.get(self.insurance_type or '', self.insurance_type or '')

    @property
    def list_has_installment_badge(self):
        """Legacy list badge: only for old rows without an explicit frequency."""
        return bool(self.has_installment and not self.premium_frequency)

    @property
    def has_structured_object_data(self):
        return any([
            self.brand,
            self.model,
            self.condition,
            self.equipment_type,
            self.power_or_capacity,
            self.acquisition_cost_value,
            self.acquisition_cost_currency,
        ])

    @property
    def object_display_name(self):
        parts = [part.strip() for part in [self.brand or '', self.model or ''] if part and part.strip()]
        if parts:
            return ' '.join(parts)
        description = (self.object_description or '').strip()
        if description == 'Предмет лизинга не указан' and self.is_pledged_property:
            return 'Объект страхования не указан'
        return description

    @property
    def condition_label(self):
        return self.get_condition_display() if self.condition else ''

    @property
    def is_new_object(self):
        return self.condition == 'new'

    @property
    def object_summary(self):
        return self._object_summary(include_source_object_count=True)

    @property
    def object_summary_without_source_count(self):
        return self._object_summary(include_source_object_count=False)

    @property
    def source_object_count_label(self):
        count = self.source_object_count or 0
        if count <= 1:
            return ''

        if count % 10 == 1 and count % 100 != 11:
            noun = 'штука'
        elif count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
            noun = 'штуки'
        else:
            noun = 'штук'
        return f'{count} {noun}'

    def _object_summary(self, *, include_source_object_count):
        has_object_source = self.has_structured_object_data or bool((self.object_description or '').strip())
        if has_object_source:
            base_name = self.object_display_name

            parts = []
            if base_name:
                parts.append(base_name)

            year = (self.manufacturing_year or '').strip()
            if year:
                parts.append(f'{year} г.')

            condition_label = self.condition_label
            if condition_label:
                parts.append(condition_label)

            acquisition_cost = self.acquisition_cost_display
            if acquisition_cost:
                if self.is_pledged_property:
                    acquisition_cost = f'стоимость за ед. {acquisition_cost}'
                parts.append(acquisition_cost)

            if include_source_object_count and (self.source_object_count or 0) > 1:
                parts.append(f'×{self.source_object_count}')

            summary = ', '.join(part for part in parts if part).strip()
            if summary:
                return summary[:1000]

        fallback = (self.object_description or '').strip()
        if fallback:
            return fallback[:1000]

        return ''

    @property
    def lease_duration_label(self):
        """Длительность договора лизинга: «4 г. 3 мес.», «1 г.»; пусто без обеих дат. Дата окончания — включительно,
        срок округляется до ближайшего целого месяца."""
        start, end = self.lease_start_date, self.lease_end_date
        if not start or not end or end <= start:
            return ''
        # Дата окончания входит в срок: 04.10.2026 — 03.10.2027 — это полный год, а не 11 мес.
        end = end + timedelta(days=1)
        months = (end.year - start.year) * 12 + (end.month - start.month)
        if end.day < start.day:
            months -= 1
        # Окончание лизинга обычно — день платежа (5, 15, 20 число), начало — любой день: 25.10.2026 — 20.10.2028
        # это 2 г., а не «1 г. 11 мес.» (письмо 2026-10-22). Остаток от 15 дней считаем полным месяцем.
        year, month = divmod(start.month - 1 + months, 12)
        anchor_year = start.year + year
        anchor = date(anchor_year, month + 1, min(start.day, calendar.monthrange(anchor_year, month + 1)[1]))
        if (end - anchor).days >= 15:
            months += 1
        if months <= 0:
            return ''
        years, rest = divmod(months, 12)
        parts = []
        if years:
            parts.append(f'{years} г.')
        if rest:
            parts.append(f'{rest} мес.')
        return ' '.join(parts)

    @property
    def lease_term_display(self):
        """«20.09.2024 — 20.12.2028 (4 г. 3 мес.)»; «с 20.09.2024» / «по 20.12.2028», если известна одна дата."""
        start, end = self.lease_start_date, self.lease_end_date
        if start and end:
            duration = self.lease_duration_label
            text = f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"
            return f"{text} ({duration})" if duration else text
        if start:
            return f"с {start:%d.%m.%Y}"
        if end:
            return f"по {end:%d.%m.%Y}"
        return ''

    @property
    def franchise_amount_labels(self):
        """[«30 000 руб.», «50 000 руб.»] — варианты размера франшизы; пусто, если не указаны."""
        from .franchise import format_amount

        labels = []
        for amount in self.franchise_amounts or []:
            try:
                labels.append(format_amount(amount, self.franchise_unit))
            except (InvalidOperation, TypeError, ValueError):
                continue
        return labels

    @property
    def franchise_amount_display(self):
        """«30 000 руб.» или «30 000 руб. / 50 000 руб.»; пусто, если размер не указан."""
        return ' / '.join(self.franchise_amount_labels)

    @property
    def franchise_variants(self):
        """Варианты расчёта по франшизе: [«без франшизы», «с франшизой 30 000 руб.», …]."""
        labels = self.franchise_amount_labels
        variants = ['без франшизы'] if self.franchise_type in ('none', 'both_variants') else []
        if self.franchise_type in ('with_franchise', 'both_variants'):
            variants += [f'с франшизой {label}' for label in labels] or ['с франшизой']
        return variants

    @property
    def franchise_display(self):
        """Франшиза одной строкой для карточки, PDF и выгрузок (без просьб к страховщику)."""
        variants = self.franchise_variants
        if self.franchise_type == 'none':
            return 'Без франшизы'
        if len(variants) > 2 or (self.franchise_type == 'with_franchise' and len(variants) > 1):
            return 'Варианты: ' + '; '.join(variants)
        if self.franchise_type == 'both_variants':
            return 'Оба варианта: ' + ' и '.join(variants)
        return variants[0][:1].upper() + variants[0][1:]

    @property
    def acquisition_cost_display(self):
        if self.acquisition_cost_value is None:
            return ''
        value = self.acquisition_cost_value
        if not hasattr(value, 'to_integral_value'):
            try:
                value = Decimal(str(value))
            except (InvalidOperation, TypeError, ValueError):
                return ''
        if value == value.to_integral_value():
            amount = f"{value:,.0f}".replace(",", " ")
        else:
            amount = f"{value:,.2f}".replace(",", " ")
        if self.acquisition_cost_currency:
            return f"{amount} {self.acquisition_cost_currency}"
        return amount
    

    
    def __str__(self):
        return f"{self.get_display_name()} - {self.client_name} ({self.get_status_display()})"
    
    OBJECT_CATALOG_SOURCE_FIELDS = ('object_description', 'brand', 'model', 'insurance_type', 'dfa_number')
    OBJECT_CATALOG_FIELDS = ('object_brand', 'object_class', 'machine_kind')

    def refresh_object_catalog(self):
        """Пересчитать марку, класс и вид машины по справочнику техники."""
        info = classify_request(self)
        self.object_brand, self.object_class, self.machine_kind = info.brand, info.object_class, info.machine_kind

    def save(self, *args, **kwargs):
        """Override save method to set automatic response deadline in Moscow timezone."""
        update_fields = kwargs.get('update_fields')
        if update_fields is None:
            self.refresh_object_catalog()
        elif set(update_fields) & set(self.OBJECT_CATALOG_SOURCE_FIELDS):
            self.refresh_object_catalog()
            kwargs['update_fields'] = set(update_fields) | set(self.OBJECT_CATALOG_FIELDS)
        if not self.response_deadline:
            # N рабочих часов по производственному календарю (core.business_time)
            self.response_deadline = response_deadline()
        
        kind_fields = {'is_seized_property', 'is_pledged_property'}
        if not self._state.adding and (update_fields is None or kind_fields.intersection(update_fields)):
            from django.db import transaction
            from summaries.services.policy_reservation import check_kind_change

            with transaction.atomic():
                previous = type(self).objects.select_for_update().get(pk=self.pk)
                if update_fields is not None:
                    for field in kind_fields.difference(update_fields):
                        setattr(self, field, getattr(previous, field))
                self.property_kind_version = previous.property_kind_version
                if self.property_kind != previous.property_kind:
                    check_kind_change(previous)
                    self.property_kind_version += 1
                    if update_fields is not None:
                        kwargs['update_fields'] = set(kwargs['update_fields']) | {'property_kind_version'}
                return super().save(*args, **kwargs)

        return super().save(*args, **kwargs)

    @property
    def property_kind(self):
        if self.is_pledged_property:
            return 'pledged'
        return 'seized' if self.is_seized_property else 'ordinary'

    def get_moscow_time(self, field_name):
        """Возвращает время поля в московском часовом поясе"""
        try:
            field_value = getattr(self, field_name)
            if field_value:
                moscow_tz = pytz.timezone('Europe/Moscow')
                return field_value.astimezone(moscow_tz)
        except AttributeError:
            pass
        return None
    
    @property
    def created_at_moscow(self):
        """Возвращает время создания в московском часовом поясе"""
        return self.get_moscow_time('created_at')
    
    @property
    def response_deadline_moscow(self):
        """Возвращает срок ответа в московском часовом поясе"""
        return self.get_moscow_time('response_deadline')
    
    def to_dict(self) -> Dict[str, Any]:
        """Преобразует модель в словарь для использования в шаблонах с московским временем"""
        moscow_deadline = self.get_moscow_time('response_deadline')
        return {
            'client_name': self.client_name,
            'inn': self.inn,
            'insurance_type': self.insurance_type,
            'insurance_period': self.insurance_period or 'не указан',
            'object_display_name': self.object_display_name,
            'object_summary': self.object_summary,
            'object_description': self.object_description,
            'dfa_number': self.dfa_number,
            'is_attachment_equipment': self.is_attachment_equipment,
            'is_pledged_property': self.is_pledged_property,
            'is_seized_property': self.is_seized_property,
            'insured_party': self.insured_party,
            'pledge_owner_name': self.pledge_owner if self.is_pledged_property else '',
            'request_insurance_sum_from_insurers': (
                self.is_pledged_property and self.request_insurance_sum_from_insurers
            ),
            'branch': self.branch,
            'franchise_type': self.franchise_type,
            'franchise_variants': self.franchise_variants,
            'lease_start_date': self.lease_start_date.strftime('%d.%m.%Y') if self.lease_start_date else '',
            'lease_end_date': self.lease_end_date.strftime('%d.%m.%Y') if self.lease_end_date else '',
            'lease_duration': self.lease_duration_label,
            'has_installment': self.has_installment,
            'has_autostart': self.has_autostart,
            'has_casco_ce': self.has_casco_ce,
            'has_transportation': self.has_transportation,
            'transportation_departure': self.transportation_departure or '',
            'transportation_destination': self.transportation_destination or '',
            'transportation_days': self.transportation_days,
            'has_construction_work': self.has_construction_work,
            'rnpk_request_mode': self.rnpk_request_mode,
            'osvr_request_mode': self.osvr_request_mode,
            'created_at': self.created_at,
            'insurer_note': self.insurer_note,
            'item_no': self.item_no,
            'item_count': self.item_count,
            'response_deadline': moscow_deadline.strftime('%H:%M %d.%m.%Y') if moscow_deadline else None,
            # Дополнительные параметры КАСКО/спецтехника
            'key_completeness': self.key_completeness or 'не указано',
            'pts_psm': self.pts_psm or 'не указано',
            'creditor_bank': self.creditor_bank or 'не указано',
            'usage_purposes': self.usage_purposes or 'не указано',
            'telematics_complex': self.telematics_complex or 'не указано',
            'anti_theft_systems': self.anti_theft_systems or '',
            # Дополнительные параметры для страхования имущества
            'insurance_territory': self.insurance_territory or 'не указано',
            # Год выпуска предмета лизинга
            'manufacturing_year': self.manufacturing_year or 'не указан',
            'condition_label': self.condition_label or 'не указан',
            # ФИО Менеджера
            'manager_name': self.manager_name or 'не указано',
            # Статус сделки
            'deal_status': self.get_deal_status_display(),
        }
    
    def can_create_summary(self) -> bool:
        """Проверяет, можно ли создать свод для этой заявки"""
        if self.status != 'emails_sent' or hasattr(self, 'summary'):
            return False
        if settings.FLOW_MAIL_ENABLED:
            from flow_mail.ledger import has_current_request
            return has_current_request(self)
        return True
    
    def get_summary_status(self) -> str:
        """Возвращает статус свода или информацию о его отсутствии"""
        if hasattr(self, 'summary'):
            return self.summary.get_status_display()
        elif self.status == 'emails_sent':
            return 'Ожидает создания свода'
        else:
            return 'Свод недоступен'


class RequestAttachment(models.Model):
    """Модель вложений к заявке"""
    
    request = models.ForeignKey(InsuranceRequest, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='attachments/%Y/%m/%d/', verbose_name='Файл')
    original_filename = models.CharField(max_length=255, verbose_name='Оригинальное имя файла')
    file_type = models.CharField(max_length=50, verbose_name='Тип файла')
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата загрузки')
    
    class Meta:
        verbose_name = 'Вложение'
        verbose_name_plural = 'Вложения'
    
    def __str__(self):
        return f"{self.original_filename} (Заявка {self.request.get_display_name()})"


class RequestFieldEdit(models.Model):
    """Одна ручная правка оператора относительно распознанного парсером.

    Нормализованный источник для аналитики качества парсера (какие поля
    операторы правят чаще всего, по филиалам/операторам, динамика). Строки
    создаются пакетно при сохранении заявки из V2-превью. Общие (scope=
    'common') правки записываются один раз на партию (к первой заявке),
    объектные (scope='object') — к своей заявке-сестре.

    scope='post' — правка уже сохранённой V2-заявки (форма редактирования,
    админка и т. п.), пишется сигналом `record_post_creation_edits`; кто правил —
    в `edited_by`. Хранится бессрочно, в отличие от журнала easy-audit.
    """

    INTAKE_SCOPES = ('common', 'object')
    SCOPE_CHOICES = [
        ('common', 'Общее поле'),
        ('object', 'Поле объекта'),
        ('post', 'После создания'),
    ]
    EDIT_TYPE_CHOICES = [
        ('filled', 'Дозаполнено'),
        ('cleared', 'Очищено'),
        ('changed', 'Исправлено'),
    ]

    request = models.ForeignKey(
        InsuranceRequest,
        on_delete=models.CASCADE,
        related_name='field_edits',
        verbose_name='Заявка',
    )
    scope = models.CharField(
        max_length=10, choices=SCOPE_CHOICES, default='common',
        verbose_name='Область поля',
    )
    edited_by = models.ForeignKey(
        'auth.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Кто правил',
        help_text='Заполняется для правок после создания; правки на входе делает автор заявки',
    )
    field_name = models.CharField(max_length=100, db_index=True, verbose_name='Поле')
    field_label = models.CharField(max_length=255, verbose_name='Подпись поля')
    original_value = models.TextField(blank=True, verbose_name='Распознано из Excel')
    modified_value = models.TextField(blank=True, verbose_name='Внёс оператор')
    edit_type = models.CharField(
        max_length=10, choices=EDIT_TYPE_CHOICES, default='changed',
        db_index=True, verbose_name='Тип правки',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='Дата правки')

    class Meta:
        verbose_name = 'Ручная правка поля'
        verbose_name_plural = 'Ручные правки полей'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['field_name', 'edit_type']),
            models.Index(fields=['created_at']),
        ]

    def __str__(self):
        return f"{self.field_label}: {self.original_value!r} → {self.modified_value!r}"
