from django.db import models
from django.contrib.auth.models import User
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from insurance_requests.models import InsuranceRequest
from .response_sections import CE_RISKS_CHOICES, OSVR_CHOICES, SMR_CHOICES, INSPECTION_CHOICES, INSPECTION_LEGACY_CHOICES, RNPK_CHOICES, EQUIPMENT_ASSEMBLY_CHOICES
from decimal import Decimal


class InsuranceCompany(models.Model):
    """Модель для управления списком страховых компаний"""
    
    name = models.CharField(
        max_length=255, 
        unique=True, 
        verbose_name='Название компании',
        help_text='Уникальное название страховой компании'
    )
    display_name = models.CharField(
        max_length=255, 
        verbose_name='Отображаемое название',
        help_text='Название для отображения в формах (может совпадать с основным названием)'
    )
    is_active = models.BooleanField(
        default=True, 
        verbose_name='Активная',
        help_text='Доступна ли компания для выбора в формах'
    )
    is_other = models.BooleanField(
        default=False, 
        verbose_name='Значение "другое"',
        help_text='Является ли это значением "другое" для нестандартных компаний'
    )
    sort_order = models.PositiveIntegerField(
        default=100, 
        verbose_name='Порядок сортировки',
        help_text='Порядок отображения в списках (меньшее значение = выше в списке)'
    )
    logo_code = models.CharField(
        max_length=40,
        blank=True,
        verbose_name='Код логотипа',
        help_text='Имя файла логотипа в static/img/insurers/ без «.png» (например, alfa). '
                  'Пусто — вместо логотипа показывается первая буква названия.',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата обновления')
    
    class Meta:
        verbose_name = 'Страховая компания'
        verbose_name_plural = 'Страховые компании'
        ordering = ['sort_order', 'name']
    
    def __str__(self):
        return self.display_name or self.name
    
    def clean(self):
        """Валидация модели"""
        super().clean()
        
        # Проверяем, что есть только одно значение "другое"
        if self.is_other:
            existing_other = InsuranceCompany.objects.filter(is_other=True)
            if self.pk:
                existing_other = existing_other.exclude(pk=self.pk)
            if existing_other.exists():
                raise ValidationError({
                    'is_other': 'Может существовать только одно значение "другое"'
                })
        
        # Устанавливаем display_name равным name, если не указано
        if not self.display_name:
            self.display_name = self.name
    
    def save(self, *args, **kwargs):
        """Переопределенное сохранение с валидацией"""
        self.full_clean()
        super().save(*args, **kwargs)
    
    def get_offers_count(self):
        """Возвращает количество предложений от этой компании"""
        return InsuranceOffer.objects.filter(company_name=self.name).count()
    
    def has_offers(self):
        """Проверяет, есть ли предложения от этой компании"""
        return self.get_offers_count() > 0
    
    @classmethod
    def get_choices_for_forms(cls):
        """Возвращает список выборов для использования в формах"""
        companies = cls.objects.filter(is_active=True).order_by('sort_order', 'name')
        choices = [('', 'Выберите страховщика')]
        choices.extend([(company.name, company.display_name) for company in companies])
        return choices
    
    @classmethod
    def get_company_names(cls):
        """Возвращает список названий активных компаний"""
        return list(cls.objects.filter(is_active=True).values_list('name', flat=True))
    
    @classmethod
    def is_valid_company_name(cls, name):
        """Проверяет, является ли название компании валидным"""
        if not name:
            return False
        return cls.objects.filter(name=name, is_active=True).exists()


class InsuranceSummary(models.Model):
    """Модель свода предложений по заявке"""
    
    STATUS_CHOICES = [
        ('collecting', 'Сбор предложений'),
        ('ready', 'Готов к отправке'),
        ('sent', 'Отправлен в Альянс'),
        ('completed_accepted', 'Завершен: акцепт/распоряжение'),
        ('completed_rejected', 'Завершен: не будет'),
    ]
    FRANCHISE_VARIANT_CHOICES = [
        (1, 'Вариант 1 (Фр.-1 / СП-1)'),
        (2, 'Вариант 2 (Фр.-2 / СП-2)'),
    ]
    
    # Связь с заявкой
    request = models.OneToOneField(
        InsuranceRequest, 
        on_delete=models.CASCADE, 
        related_name='summary',
        verbose_name='Заявка'
    )
    
    # Основные поля
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата обновления')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='collecting', verbose_name='Статус')
    
    # Сводная информация
    total_offers = models.IntegerField(default=0, verbose_name='Количество предложений')
    
    # Файл свода
    summary_file = models.FileField(
        upload_to='summaries/%Y/%m/%d/', 
        null=True, 
        blank=True, 
        verbose_name='Файл свода'
    )
    
    # Отправка клиенту
    sent_to_client_at = models.DateTimeField(null=True, blank=True, verbose_name='Отправлен клиенту')

    # Дата фактического закрытия сделки (completed_accepted и completed_rejected)
    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Дата закрытия сделки',
        help_text='Фиксируется при переводе свода в статус "Завершен: акцепт/распоряжение" или "Завершен: не будет" '
                  '(в том числе при автозакрытии)'
    )
    
    # Примечание к своду
    notes = models.TextField(blank=True, verbose_name='Примечание', help_text='Дополнительное примечание к своду')

    # Примечание, которое фиксируется при закрытии сделки и показывается в резюме
    deal_summary_note = models.TextField(
        blank=True,
        verbose_name='Примечание к резюме',
        help_text='Примечание, показываемое в резюме по сделке'
    )
    
    # Выбранная страховая компания (для завершенных сводов)
    selected_company = models.CharField(
        max_length=255, 
        blank=True, 
        null=True,
        verbose_name='Выбранная СК',
        help_text='Страховая компания, выбранная при акцепте/распоряжении'
    )
    selected_franchise_variant = models.PositiveSmallIntegerField(
        choices=FRANCHISE_VARIANT_CHOICES,
        blank=True,
        null=True,
        verbose_name='Выбранный вариант франшизы',
        help_text='Выбранный вариант предложения (1 или 2) при акцепте/распоряжении'
    )

    # Статусы СК (analytics_redesign_2026_09, этап 2): у сводов, созданных после запуска,
    # статус свода нельзя менять, пока у какой-либо СК статус «не определён».
    company_statuses_required = models.BooleanField(
        default=False,
        verbose_name='Статусы СК обязательны',
        help_text='Свод создан после запуска статусов СК: смена статуса свода требует статуса у каждой СК'
    )
    
    class Meta:
        verbose_name = 'Свод предложений'
        verbose_name_plural = 'Своды предложений'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'completed_at']),
            models.Index(fields=['sent_to_client_at']),
        ]
    
    def __str__(self):
        return f"Свод к {self.request.get_display_name()} - {self.request.client_name}"
    
    @property
    def branch(self):
        """Возвращает филиал из связанной заявки"""
        return self.request.branch if self.request else None
    
    @property
    def dfa_number(self):
        """Возвращает номер ДФА из связанной заявки"""
        return self.request.dfa_number if self.request else None

    @property
    def deal_closed_at(self):
        """Возвращает дату закрытия сделки с обратной совместимостью."""
        return self.completed_at or self.updated_at
    
    def get_status_display(self):
        """Переопределенное отображение статусов"""
        # Get the display value from STATUS_CHOICES
        for choice_value, choice_display in self.STATUS_CHOICES:
            if choice_value == self.status:
                return choice_display
        return self.status
    
    def has_valid_offers(self):
        """Есть ли в своде хотя бы одно действительное предложение на момент просмотра."""
        return self.offers.filter(is_valid=True).exists()

    def get_offers_by_year(self, year=1):
        """Получает предложения для конкретного года страхования"""
        return self.offers.filter(insurance_year=year, is_valid=True)
    
    def get_companies_with_years(self):
        """Возвращает словарь компаний с их предложениями по годам"""
        companies = {}
        for offer in self.offers.filter(is_valid=True):
            if offer.company_name not in companies:
                companies[offer.company_name] = {}
            companies[offer.company_name][offer.insurance_year] = offer
        return companies
    
    def get_offers_grouped_by_company(self):
        """Returns offers organized by company with year breakdown and proper sorting"""
        companies = {}
        
        # Group offers by company
        for offer in self.offers.filter(is_valid=True).select_related():
            company_name = offer.company_name
            if company_name not in companies:
                companies[company_name] = []
            companies[company_name].append(offer)
        
        # Sort companies alphabetically and years numerically within each company
        sorted_companies = {}
        for company_name in sorted(companies.keys()):
            # Sort offers by year number within each company
            sorted_offers = sorted(companies[company_name], key=lambda x: x.get_year_number())
            sorted_companies[company_name] = sorted_offers
            
        return sorted_companies
    
    def get_company_year_matrix(self):
        """Returns structured data for template rendering with company-year organization"""
        companies_data = {}
        
        # Get grouped offers
        grouped_offers = self.get_offers_grouped_by_company()
        
        # Structure data for template consumption
        for company_name, offers in grouped_offers.items():
            companies_data[company_name] = {
                'name': company_name,
                'years': {},
                'offer_count': len(offers)
            }
            
            # Organize offers by year within company
            for offer in offers:
                year_key = offer.get_insurance_year_display()
                companies_data[company_name]['years'][year_key] = {
                    'offer': offer,
                    'year_number': offer.get_year_number(),
                    'insurance_sum': offer.insurance_sum,
                    'franchise_1': offer.get_franchise_display_variant1(),
                    'premium_1': offer.get_premium_with_franchise1(),
                    'franchise_2': offer.get_franchise_display_variant2(), 
                    'premium_2': offer.get_premium_with_franchise2()
                }
        
        return companies_data
    
    def get_unique_companies_count(self):
        """Возвращает количество уникальных компаний в своде"""
        return self.offers.filter(is_valid=True).values('company_name').distinct().count()
    
    def get_companies_with_year_counts(self):
        """Возвращает словарь компаний с количеством лет страхования"""
        companies = {}
        for offer in self.offers.filter(is_valid=True):
            if offer.company_name not in companies:
                companies[offer.company_name] = 0
            companies[offer.company_name] += 1
        return companies
    
    def get_unique_companies_list(self):
        """Возвращает список уникальных названий компаний (без дублирования для многолетних предложений)"""
        # Используем set() для гарантированной уникальности названий компаний
        # Это важно для многолетних предложений - одна компания должна быть в списке только один раз
        companies = set(self.offers.filter(is_valid=True).values_list('company_name', flat=True))
        return sorted(list(companies))
    
    def get_companies_choices(self):
        """Возвращает список выборов компаний для формы (только компании из предложений свода)"""
        companies = self.get_unique_companies_list()
        # companies уже отсортирован в get_unique_companies_list()
        return [('', 'Выберите страховую компанию')] + [(company, company) for company in companies]

    def get_company_available_variants(self, company_name, *, offers=None):
        """Вариант доступен, когда его премия положительна во всех действительных годах."""
        if not company_name:
            return []
        if offers is None:
            premiums = self.offers.filter(is_valid=True, company_name=company_name).values_list(
                'premium_with_franchise_1', 'premium_with_franchise_2',
            )
        else:
            premiums = [(offer.premium_with_franchise_1, offer.premium_with_franchise_2) for offer in offers]
        rows = list(premiums)
        return [variant for variant in (1, 2) if rows and all((row[variant - 1] or 0) > 0 for row in rows)]

    def requires_variant_choice(self, company_name):
        """Определяет, требуется ли ручной выбор варианта (когда доступны оба варианта)"""
        return len(self.get_company_available_variants(company_name)) > 1

    def get_default_variant(self, company_name):
        """Возвращает вариант по умолчанию, если доступен только один вариант"""
        available_variants = self.get_company_available_variants(company_name)
        if len(available_variants) == 1:
            return available_variants[0]
        return None
    
    def update_total_offers_count(self):
        """Обновляет счетчик общего количества предложений"""
        self.total_offers = self.get_unique_companies_count()
        self.save(update_fields=['total_offers'])
    
    def get_companies_summary_data(self):
        """Возвращает сводные данные о компаниях для отображения в интерфейсе"""
        companies_data = {}
        for offer in self.offers.filter(is_valid=True):
            company_name = offer.company_name
            if company_name not in companies_data:
                companies_data[company_name] = {
                    'name': company_name,
                    'years_count': 0,
                    'years': [],
                    'min_premium': None,
                    'max_premium': None,
                }
            
            company_data = companies_data[company_name]
            company_data['years_count'] += 1
            company_data['years'].append(offer.insurance_year)
            
            # Обновляем минимальную и максимальную премии
            premium = offer.premium_with_franchise_1 or 0
            if company_data['min_premium'] is None or premium < company_data['min_premium']:
                company_data['min_premium'] = premium
            if company_data['max_premium'] is None or premium > company_data['max_premium']:
                company_data['max_premium'] = premium
        
        return companies_data
    
    def get_status_display_with_color(self):
        """Возвращает статус с соответствующим цветом для Bootstrap"""
        from .status_colors import get_status_display_data
        return get_status_display_data(self.status, self.get_status_display())
    
    def get_company_notes(self):
        """Комментарии страховщиков по компаниям ({компания: [текст]}) — из «Ответа СК»: одни на все годы.
        Только у компаний с действительными предложениями."""
        companies = set(self.offers.filter(is_valid=True).values_list('company_name', flat=True))
        return {
            response.company_name: [response.notes.strip()]
            for response in self.insurer_responses.filter(company_name__in=companies).exclude(notes='')
            if response.notes.strip()
        }

    def get_company_totals(self):
        """Возвращает итоговые суммы по компаниям для многолетних предложений"""
        companies_data = {}
        
        for offer in self.offers.filter(is_valid=True).order_by('company_name', 'insurance_year'):
            company_name = offer.company_name
            if company_name not in companies_data:
                companies_data[company_name] = {
                    'offers': [],
                    'total_premium_1': Decimal('0'),
                    'total_premium_2': Decimal('0'),
                    'is_multiyear': False
                }
            
            companies_data[company_name]['offers'].append(offer)
            companies_data[company_name]['total_premium_1'] += offer.premium_with_franchise_1 or Decimal('0')
            companies_data[company_name]['total_premium_2'] += offer.premium_with_franchise_2 or Decimal('0')
        
        # Определяем многолетние предложения (более одного года)
        for company_name, data in companies_data.items():
            data['is_multiyear'] = len(data['offers']) > 1
        
        return companies_data


class InsuranceOffer(models.Model):
    """Модель предложения от страховой компании"""
    
    # Связь со сводом
    summary = models.ForeignKey(
        InsuranceSummary, 
        on_delete=models.CASCADE, 
        related_name='offers',
        verbose_name='Свод'
    )
    
    # Информация о компании
    company_name = models.CharField(max_length=255, verbose_name='Название компании')
    
    # Данные предложения
    received_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата получения')
    insurance_sum = models.DecimalField(max_digits=15, decimal_places=2, verbose_name='Страховая сумма')
    
    # Год страхования (теперь числовое поле)
    insurance_year = models.PositiveIntegerField(
        default=1,
        verbose_name='Номер года страхования',
        help_text='Числовое значение года страхования (1, 2, 3, ...)'
    )
    
    # Структурированные поля для франшиз и премий
    franchise_1 = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        verbose_name='Франшиза-1',
        help_text='Размер первой франшизы (обычно 0)'
    )
    premium_with_franchise_1 = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Премия с франшизой-1',
        help_text='Премия с первой франшизой'
    )
    franchise_2 = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Франшиза-2',
        help_text='Размер второй франшизы (обычно больше 0)'
    )
    premium_with_franchise_2 = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Премия с франшизой-2',
        help_text='Премия со второй франшизой'
    )
    
    # Условия оплаты (старые поля для обратной совместимости)
    installment_available = models.BooleanField(default=False, verbose_name='Рассрочка доступна')
    payments_per_year = models.PositiveIntegerField(
        default=1,
        verbose_name='Количество платежей в год',
        help_text='Количество платежей в год (1, 2, 3, 4, 12)'
    )
    
    # Расширенные условия рассрочки для каждого варианта премии
    installment_variant_1 = models.BooleanField(
        default=False, 
        verbose_name='Рассрочка для варианта 1',
        help_text='Доступна ли рассрочка для премии с франшизой-1'
    )
    payments_per_year_variant_1 = models.PositiveIntegerField(
        default=1,
        verbose_name='Платежей в год (вариант 1)',
        help_text='Количество платежей в год для варианта 1 (1, 2, 3, 4, 12)'
    )
    
    installment_variant_2 = models.BooleanField(
        default=False, 
        verbose_name='Рассрочка для варианта 2',
        help_text='Доступна ли рассрочка для премии с франшизой-2'
    )
    payments_per_year_variant_2 = models.PositiveIntegerField(
        default=1,
        verbose_name='Платежей в год (вариант 2)',
        help_text='Количество платежей в год для варианта 2 (1, 2, 3, 4, 12)'
    )
    
    # Валидность предложения
    is_valid = models.BooleanField(default=True, verbose_name='Действительное предложение')
    
    # Дополнительная информация
    coverage_territory = models.TextField(
        blank=True,
        null=True,
        default='',
        verbose_name='Территория страхования и территориальные ограничения',
        help_text=(
            'Территория и ограничения, подтвержденные страховщиком. '
            'Не подменяется территорией из исходной заявки.'
        )
    )
    notes = models.TextField(blank=True, verbose_name='Комментарии')
    original_email_subject = models.CharField(max_length=255, blank=True, verbose_name='Тема письма')
    
    # Вложения
    attachment_file = models.FileField(
        upload_to='offers/%Y/%m/%d/', 
        null=True, 
        blank=True, 
        verbose_name='Файл предложения'
    )
    
    class Meta:
        verbose_name = 'Предложение страховщика'
        verbose_name_plural = 'Предложения страховщиков'
        ordering = ['premium_with_franchise_1', '-received_at']
        unique_together = ['summary', 'company_name', 'insurance_year']  # Одно предложение от компании на год
    
    def __str__(self):
        return f"{self.company_name} ({self.get_insurance_year_display()}): {self.premium_with_franchise_1 or 0} ₽"
    
    @property
    def premium_per_payment(self):
        """Премия за один платеж при рассрочке (для обратной совместимости)"""
        if self.installment_available and self.payments_per_year > 1:
            return (self.premium_with_franchise_1 or 0) / self.payments_per_year
        return self.premium_with_franchise_1 or 0
    
    def get_installment_display(self):
        """Возвращает описание условий рассрочки (для обратной совместимости)"""
        if not self.installment_available or self.payments_per_year <= 1:
            return "Единовременно"
        return f"{self.payments_per_year} платежей в год"
    
    def get_payment_amount(self, franchise_variant=1):
        """Возвращает размер одного платежа для указанного варианта франшизы (для обратной совместимости)"""
        if franchise_variant == 1:
            premium = self.premium_with_franchise_1 or 0
        else:
            premium = self.premium_with_franchise_2 or self.premium_with_franchise_1 or 0
        
        if self.installment_available and self.payments_per_year > 1:
            return premium / self.payments_per_year
        return premium
    
    def get_payment_amount_variant_1(self):
        """Размер платежа для варианта 1 с учетом рассрочки"""
        premium = self.premium_with_franchise_1 or 0
        if self.installment_variant_1 and self.payments_per_year_variant_1 > 1:
            return premium / self.payments_per_year_variant_1
        return premium
    
    def get_payment_amount_variant_2(self):
        """Размер платежа для варианта 2 с учетом рассрочки"""
        premium = self.premium_with_franchise_2 or 0
        if self.installment_variant_2 and self.payments_per_year_variant_2 > 1:
            return premium / self.payments_per_year_variant_2
        return premium
    
    def get_installment_display_variant_1(self):
        """Возвращает описание условий рассрочки для варианта 1"""
        if not self.installment_variant_1 or self.payments_per_year_variant_1 <= 1:
            return "Единовременно"
        return f"{self.payments_per_year_variant_1} платежей в год"
    
    def get_installment_display_variant_2(self):
        """Возвращает описание условий рассрочки для варианта 2"""
        if not self.installment_variant_2 or self.payments_per_year_variant_2 <= 1:
            return "Единовременно"
        return f"{self.payments_per_year_variant_2} платежей в год"
    
    def has_installment_variant_1(self):
        """Проверяет, доступна ли рассрочка для варианта 1"""
        return self.installment_variant_1 and self.payments_per_year_variant_1 > 1
    
    def has_installment_variant_2(self):
        """Проверяет, доступна ли рассрочка для варианта 2"""
        return self.installment_variant_2 and self.payments_per_year_variant_2 > 1
    
    @property
    def effective_premium_with_franchise(self):
        """Эффективная премия с франшизой"""
        return self.premium_with_franchise_1 or 0
    
    @property
    def effective_premium_without_franchise(self):
        """Эффективная премия без франшизы (вторая франшиза)"""
        return self.premium_with_franchise_2 or self.premium_with_franchise_1 or 0
    
    @property
    def effective_franchise_amount(self):
        """Эффективная франшиза (первая франшиза)"""
        return self.franchise_1
    
    def get_year_number(self):
        """Возвращает номер года страхования"""
        return self.insurance_year
    
    def get_insurance_year_display(self):
        """Возвращает год страхования с добавлением слова 'год'"""
        return f"{self.insurance_year} год"
    
    def get_franchise_display_variant1(self):
        """Returns formatted franchise-1 amount or default indicator"""
        if self.franchise_1 == 0:
            return "0"
        return f"{self.franchise_1:,.0f} ₽"
    
    def get_franchise_display_variant2(self):
        """Returns formatted franchise-2 amount or default indicator"""
        if not self.has_second_franchise_variant():
            return "Нет"
        if self.franchise_2 is None or self.franchise_2 == 0:
            return "0"
        return f"{self.franchise_2:,.0f} ₽"
    
    def get_premium_with_franchise1(self):
        """Returns premium with franchise-1 (typically with zero franchise)"""
        return self.premium_with_franchise_1 or 0
    
    def get_premium_with_franchise2(self):
        """Returns premium with franchise-2 (typically with non-zero franchise)"""
        return self.premium_with_franchise_2 or self.premium_with_franchise_1 or 0
    
    def has_second_franchise_variant(self):
        """Проверяет, есть ли второй вариант предложения.

        Признаком наличия второго варианта считается заполненная premium_with_franchise_2.
        Отсутствующая franchise_2 трактуется как 0 (по аналогии с franchise_1, у которой default=0):
        это нужно, чтобы кейс "оба варианта с франшизой 0, второй отличается лишь доп. риском"
        корректно выгружался в Excel, а не оставлял ячейки шаблона с заглушками.
        """
        return self.premium_with_franchise_2 is not None
    

    
    def get_franchise_variants(self):
        """Возвращает список всех вариантов франшизы с премиями"""
        variants = [{
            'franchise': self.franchise_1,
            'premium': self.premium_with_franchise_1,
            'franchise_display': self.get_franchise_display_variant1(),
            'variant_number': 1
        }]
        
        if self.has_second_franchise_variant():
            variants.append({
                'franchise': self.franchise_2 if self.franchise_2 is not None else Decimal('0'),
                'premium': self.premium_with_franchise_2,
                'franchise_display': self.get_franchise_display_variant2(),
                'variant_number': 2
            })
        
        return variants
    
    def clean(self):
        """Валидация модели на уровне объекта"""
        super().clean()
        
        # Импортируем функцию валидации из constants
        from .constants import is_valid_company_name, normalize_company_name
        
        # Нормализуем название компании
        if self.company_name:
            self.company_name = normalize_company_name(self.company_name)
        
        # Валидируем название страховой компании
        if self.company_name and not is_valid_company_name(self.company_name):
            raise ValidationError({
                'company_name': f'Недопустимое название страховой компании: "{self.company_name}". '
                               f'Выберите компанию из предопределенного списка или используйте "другое".'
            })
        
        # Дополнительная валидация: проверяем, что название не пустое
        if not self.company_name:
            raise ValidationError({
                'company_name': 'Название страховой компании не может быть пустым.'
            })
    
    def save(self, *args, **kwargs):
        """Переопределенное сохранение с автоматической валидацией"""
        # Выполняем валидацию перед сохранением
        self.full_clean()
        super().save(*args, **kwargs)


class SummaryCompanyStatus(models.Model):
    """Статус страховой компании в своде: запрошена ли, отказала ли, дала ли предложение.

    docs/improvement_plans/analytics_redesign_2026_09.md, этап 2. «Предложение» выставляется
    автоматически по наличию InsuranceOffer (summaries.services.company_statuses), остальные
    статусы — сотрудником на карточке свода. Смены пишутся в StatusEvent.
    """

    UNDEFINED = 'undefined'
    NOT_REQUESTED = 'not_requested'
    REQUESTED = 'requested'
    DECLINED = 'declined'
    OFFERED = 'offered'
    STATUS_CHOICES = [
        (UNDEFINED, 'Не определён'),
        (NOT_REQUESTED, 'Не запрашивалась'),
        (REQUESTED, 'Запрошена'),
        (DECLINED, 'Отказ'),
        (OFFERED, 'Предложение'),
    ]
    MANUAL_STATUSES = (NOT_REQUESTED, REQUESTED, DECLINED)

    summary = models.ForeignKey(
        InsuranceSummary,
        on_delete=models.CASCADE,
        related_name='company_statuses',
        verbose_name='Свод',
    )
    company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.PROTECT,
        related_name='summary_statuses',
        verbose_name='Страховая компания',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=UNDEFINED, verbose_name='Статус')
    status_changed_at = models.DateTimeField(null=True, blank=True, verbose_name='Статус изменён')
    changed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Кто изменил',
    )
    restored = models.BooleanField(
        default=False,
        verbose_name='Восстановлен',
        help_text='Статус восстановлен для старого свода по предложениям и примечанию (задача 2.5)',
    )

    class Meta:
        verbose_name = 'Статус СК в своде'
        verbose_name_plural = 'Статусы СК в сводах'
        ordering = ['company__sort_order', 'company__name']
        constraints = [
            models.UniqueConstraint(fields=['summary', 'company'], name='unique_summary_company_status'),
        ]
        indexes = [
            models.Index(fields=['company', 'status']),
        ]

    def __str__(self):
        return f'{self.company} в своде #{self.summary_id}: {self.get_status_display()}'


class InsurerResponse(models.Model):
    """Ответ страховой компании целиком: данные, общие для всех лет ответа.

    docs/improvement_plans/insurer_response_v2.md, §5. Одна строка на пару «свод + компания»
    (компания — по названию, как в InsuranceOffer.company_name). Цифры по годам остаются в годовых
    InsuranceOffer. Поля дополнительных блоков (осмотр, риски РНПК, доп. риски C/E, перевозка) описаны в реестре
    summaries/response_sections.py; значения блока, который по заявке не нужен, не сохраняются.
    """

    TEMPLATE_V1 = 1
    TEMPLATE_V2 = 2
    TEMPLATE_VERSION_CHOICES = [
        (TEMPLATE_V1, 'Шаблон V1 или ручной ввод'),
        (TEMPLATE_V2, 'Шаблон V2'),
    ]

    summary = models.ForeignKey(
        InsuranceSummary,
        on_delete=models.CASCADE,
        related_name='insurer_responses',
        verbose_name='Свод',
    )
    company_name = models.CharField(max_length=255, verbose_name='Страховая компания')
    template_version = models.PositiveSmallIntegerField(
        choices=TEMPLATE_VERSION_CHOICES,
        default=TEMPLATE_V1,
        verbose_name='Версия шаблона ответа',
    )
    inspection_status = models.CharField(
        max_length=20,
        choices=list(INSPECTION_CHOICES + INSPECTION_LEGACY_CHOICES),
        blank=True,
        default='',
        verbose_name='Осмотр',
        help_text='Ответ страховщика: нужен ли осмотр предмета лизинга',
    )
    rnpk_status = models.CharField(
        max_length=20,
        choices=list(RNPK_CHOICES),
        blank=True,
        default='',
        verbose_name='Риски РНПК',
        help_text='Для спецтехники и имущества',
    )
    osvr_status = models.CharField(
        max_length=20,
        choices=list(OSVR_CHOICES),
        blank=True,
        default='',
        verbose_name='Риски ОСВР',
        help_text='Филиал «Краснодар»: включены ли риски ОСВР (обстрелы, БПЛА, работа ПВО)',
    )
    osvr_terms = models.TextField(blank=True, default='', verbose_name='ОСВР: ограничения и лимит')
    ce_risks_status = models.CharField(
        max_length=20,
        choices=list(CE_RISKS_CHOICES),
        blank=True,
        default='',
        verbose_name='Доп. риски C/E',
        help_text='Для КАСКО кат. C/E: включены ли расширенные риски (вне дорог, провал грунта, переворот, опрокидывание)',
    )
    ce_risks_comment = models.TextField(blank=True, default='', verbose_name='Доп. риски C/E: какие включены')
    transport_cost = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Стоимость страхования перевозки, ₽',
        help_text='Если в заявке требуется перевозка',
    )
    transport_terms = models.TextField(blank=True, default='', verbose_name='Условия перевозки')
    coverage_territory = models.TextField(
        blank=True,
        null=True,
        default=None,
        verbose_name='Территория страхования и территориальные ограничения',
        help_text='Одна на страховщика в своде (на весь полис). Пусто (NULL) — ответ получен до сбора территории',
    )
    notes = models.TextField(blank=True, default='', verbose_name='Комментарии страховщика')
    smr_status = models.CharField(
        max_length=20,
        choices=list(SMR_CHOICES),
        blank=True,
        default='',
        verbose_name='СМР',
        help_text='Если в заявке требуется страхование монтажных (строительно-монтажных) работ',
    )
    smr_cost = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Премия за СМР, ₽',
        help_text='Если СМР страхуется отдельно от премии по годам',
    )
    smr_terms = models.TextField(blank=True, default='', verbose_name='Условия СМР')
    equipment_assembly_status = models.CharField(
        max_length=20, choices=list(EQUIPMENT_ASSEMBLY_CHOICES), blank=True, default='',
        verbose_name='Монтаж/демонтаж спецтехники: статус покрытия',
    )
    equipment_assembly_rate = models.DecimalField(
        max_digits=9, decimal_places=4, null=True, blank=True,
        verbose_name='Монтаж/демонтаж: дополнительный тариф, %',
        help_text='Процентные пункты: 0,15 означает 0,15%.',
    )
    equipment_assembly_cost = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        verbose_name='Монтаж/демонтаж: дополнительная премия, ₽',
    )
    equipment_assembly_cost_basis = models.TextField(blank=True, default='', verbose_name='Монтаж/демонтаж: порядок и база начисления')
    equipment_assembly_terms = models.TextField(blank=True, default='', verbose_name='Монтаж/демонтаж: ограничения и условия')
    source_file = models.FileField(
        upload_to='responses/%Y/%m/%d/',
        null=True,
        blank=True,
        verbose_name='Файл ответа',
    )
    received_at = models.DateTimeField(auto_now_add=True, verbose_name='Получен')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Изменён')
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Кто загрузил',
    )

    class Meta:
        verbose_name = 'Ответ СК'
        verbose_name_plural = 'Ответы СК'
        ordering = ['summary_id', 'company_name']
        constraints = [
            models.UniqueConstraint(fields=['summary', 'company_name'], name='unique_summary_insurer_response'),
        ]

    def __str__(self):
        return f'{self.company_name} в своде #{self.summary_id}'

    def clean(self):
        super().clean()
        from django.core.exceptions import ValidationError
        from .equipment_assembly import FIELDS, EquipmentAssemblyError, clean_values

        try:
            values = clean_values({name: getattr(self, name) for name in FIELDS})
        except EquipmentAssemblyError as error:
            raise ValidationError(str(error)) from error
        for name, value in values.items():
            setattr(self, name, value)


class SummaryTemplate(models.Model):
    """Модель шаблона для генерации сводов"""
    
    name = models.CharField(max_length=255, verbose_name='Название шаблона')
    description = models.TextField(blank=True, verbose_name='Описание')
    
    # Шаблон Excel файла
    template_file = models.FileField(
        upload_to='summary_templates/', 
        verbose_name='Файл шаблона'
    )
    
    # Настройки шаблона
    is_active = models.BooleanField(default=True, verbose_name='Активный')
    is_default = models.BooleanField(default=False, verbose_name='По умолчанию')
    
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата обновления')
    
    class Meta:
        verbose_name = 'Шаблон свода'
        verbose_name_plural = 'Шаблоны сводов'
        ordering = ['-is_default', 'name']
    
    def __str__(self):
        return self.name
    
    def save(self, *args, **kwargs):
        # Если этот шаблон устанавливается как default, убираем флаг у других
        if self.is_default:
            SummaryTemplate.objects.filter(is_default=True).update(is_default=False)
        super().save(*args, **kwargs)


class StatusEvent(models.Model):
    """Аудит смен статусов на InsuranceRequest и InsuranceSummary.

    Запись создаётся pre_save-сигналом, когда у объекта меняется поле `status`.
    Используется для аналитики time-to-* и ленты активности сотрудников.
    """

    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        verbose_name='Тип объекта',
    )
    object_id = models.PositiveIntegerField(verbose_name='ID объекта')
    target = GenericForeignKey('content_type', 'object_id')

    from_status = models.CharField(
        max_length=32,
        blank=True,
        verbose_name='Прошлый статус',
        help_text='Пусто, если событие — создание объекта',
    )
    to_status = models.CharField(max_length=32, verbose_name='Новый статус')

    changed_at = models.DateTimeField(auto_now_add=True, verbose_name='Когда')
    changed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Кто изменил',
    )
    note = models.CharField(max_length=255, blank=True, verbose_name='Примечание')

    class Meta:
        verbose_name = 'Событие смены статуса'
        verbose_name_plural = 'События смены статусов'
        ordering = ['-changed_at']
        indexes = [
            models.Index(fields=['content_type', 'object_id', 'changed_at']),
            models.Index(fields=['changed_at']),
            models.Index(fields=['changed_by', 'changed_at']),
        ]

    def __str__(self):
        return f'{self.content_type} #{self.object_id}: {self.from_status or "—"} → {self.to_status}'


class UserDailyActivity(models.Model):
    """Дневной агрегат активности сотрудника по журналам easy-audit.

    Сырые просмотры страниц (RequestEvent) хранятся 1 день, поэтому каждую ночь
    перед чисткой журнала сюда сворачивается вчерашний день. Входы и действия
    (LoginEvent, CRUDEvent) хранятся 365 дней — по ним дни можно пересобрать.
    Дата — по Europe/Moscow. См. docs/improvement_plans/analytics_redesign_2026_09.md, 4.1.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='daily_activity',
        verbose_name='Сотрудник',
    )
    date = models.DateField(verbose_name='Дата (МСК)')

    logins_count = models.PositiveIntegerField(default=0, verbose_name='Входов')
    page_views = models.PositiveIntegerField(
        default=0, verbose_name='Просмотров страниц', help_text='GET-запросы пользователя'
    )
    form_actions = models.PositiveIntegerField(
        default=0, verbose_name='Отправок форм', help_text='POST/PUT/DELETE-запросы пользователя'
    )
    crud_actions = models.PositiveIntegerField(
        default=0, verbose_name='Изменений данных', help_text='Создания, изменения и удаления записей'
    )
    crud_by_model = models.JSONField(
        default=dict, blank=True, verbose_name='Изменения по типам записей',
        help_text='{"insuranceoffer": {"create": 5, "update": 2, "delete": 0}, ...}',
    )
    sections = models.JSONField(
        default=dict, blank=True, verbose_name='Разделы', help_text='Число запросов по разделам приложения'
    )
    hourly = models.JSONField(
        default=dict, blank=True, verbose_name='События по часам',
        help_text='{"9": 12, "10": 30, ...} — число событий по часам (МСК)',
    )

    first_seen_at = models.DateTimeField(null=True, blank=True, verbose_name='Первое появление')
    last_seen_at = models.DateTimeField(null=True, blank=True, verbose_name='Последнее появление')
    sessions_count = models.PositiveIntegerField(default=0, verbose_name='Сессий')
    active_minutes = models.PositiveIntegerField(
        default=0, verbose_name='Активных минут',
        help_text='Сумма сессий: события с разрывом не больше 30 минут, минимум 5 минут на сессию',
    )
    has_request_data = models.BooleanField(
        default=False, verbose_name='Есть данные о просмотрах',
        help_text='False — день собран только по входам и изменениям (просмотры страниц уже удалены из журнала)',
    )
    computed_at = models.DateTimeField(auto_now=True, verbose_name='Пересчитано')

    class Meta:
        verbose_name = 'Активность сотрудника за день'
        verbose_name_plural = 'Активность сотрудников по дням'
        ordering = ['-date', 'user']
        constraints = [
            models.UniqueConstraint(fields=['user', 'date'], name='unique_user_daily_activity'),
        ]
        indexes = [
            models.Index(fields=['date']),
        ]

    def __str__(self):
        return f'{self.user} · {self.date:%d.%m.%Y}: {self.active_minutes} мин'


class PolicyHandoffCode(models.Model):
    """Однократный переход сотрудника к оформлению полиса. Хранится только хеш кода."""
    property_kind = models.CharField(max_length=8, default='ordinary', db_default='ordinary')
    property_kind_version = models.PositiveBigIntegerField(default=0, db_default=0)
    digest = models.CharField(max_length=64, unique=True)
    summary = models.ForeignKey(InsuranceSummary, on_delete=models.CASCADE)
    issued_by = models.ForeignKey(User, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)


class PolicyVariantDecision(models.Model):
    """Уточнение принятого варианта в историческом своде."""
    summary = models.ForeignKey(InsuranceSummary, on_delete=models.CASCADE)
    selected_company = models.CharField(max_length=255)
    variant = models.PositiveSmallIntegerField()
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)


class PolicyLinkReservation(models.Model):
    """Блокирует смену вида заявки до известного результата записи в Полисах."""

    class State(models.TextChoices):
        PENDING = 'pending'
        COMMITTED = 'committed'
        ABORTED = 'aborted'

    id = models.UUIDField(primary_key=True)
    summary = models.ForeignKey(InsuranceSummary, on_delete=models.PROTECT)
    revision = models.CharField(max_length=64)
    property_kind = models.CharField(max_length=8)
    property_kind_version = models.PositiveBigIntegerField()
    state = models.CharField(max_length=9, choices=State.choices, default=State.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['summary', 'state'])]
