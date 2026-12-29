from django.conf import settings
from django.contrib import admin
from django.utils.html import format_html, format_html_join
from django.urls import reverse
from django.utils import timezone
from core.business_time import response_deadline

from .models import InsuranceRequest, RequestAttachment, RequestFieldEdit


class HasManualEditsFilter(admin.SimpleListFilter):
    """Фильтр по наличию ручных правок оператора относительно распознанного."""
    title = 'Ручные правки оператора'
    parameter_name = 'has_manual_edits'

    def lookups(self, request, model_admin):
        return (
            ('yes', 'С правками'),
            ('no', 'Без правок'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'yes':
            return queryset.filter(manual_edits_count__gt=0)
        if self.value() == 'no':
            return queryset.filter(manual_edits_count=0)
        return queryset


@admin.register(InsuranceRequest)
class InsuranceRequestAdmin(admin.ModelAdmin):
    # Расширенный список отображения с ключевыми полями
    list_display = [
        'get_display_name', 'client_name', 'inn', 'branch',
        'insurance_type', 'status', 'manual_edits_count', 'created_at_moscow',
        'response_deadline_moscow', 'created_by'
    ]

    # Улучшенные фильтры по ключевым полям
    list_filter = [
        'status', 'insurance_type', 'branch', 'franchise_type',
        HasManualEditsFilter,
        'has_installment', 'has_autostart', 'has_casco_ce', 'has_transportation',
        'has_construction_work', 'created_at'
    ]
    
    # Расширенный поиск по ключевым полям
    search_fields = [
        'dfa_number', 'client_name', 'inn', 'branch', 
        'email_subject', 'object_description', 'brand', 'model'
    ]
    
    # Поля только для чтения
    readonly_fields = [
        'created_at', 'updated_at', 'vehicle_info', 'asset_status',
        'get_attachments_count', 'manual_edits_count', 'get_manual_edits', 'insurer_note'
    ]
    
    # Массовые операции для управления статусами и сроками ответа
    actions = ['reset_response_deadline']
    
    # Логически сгруппированные fieldsets для удобного редактирования
    fieldsets = (
        ('Основная информация', {
            'fields': (
                'created_by', 'status', 'created_at', 'updated_at', 'manager_name', 'deal_status'
            )
        }),
        ('Данные клиента', {
            'fields': (
                'client_name', 'inn', 'dfa_number', 'branch'
            )
        }),
        ('Страхование', {
            'fields': (
                'insurance_type', 'insurance_period', 'lease_start_date', 'lease_end_date',
                'brand', 'model', 'condition', 'equipment_type',
                'power_or_capacity', 'acquisition_cost_value',
                'acquisition_cost_currency', 'manufacturing_year',
                'object_description',
            )
        }),
        ('Архив загрузчика V1 (не используется)', {
            'classes': ('collapse',),
            'fields': ('vehicle_info', 'asset_status'),
        }),
        ('Параметры', {
            'fields': (
                'franchise_type', 'franchise_amounts', 'franchise_unit', 'has_installment', 'has_autostart',
                'has_casco_ce', 'has_transportation', 'has_construction_work',
                'response_deadline'
            )
        }),
        ('Перевозка (если has_transportation)', {
            'fields': (
                'transportation_departure', 'transportation_destination',
                'transportation_days',
            ),
            'classes': ('collapse',),
        }),
        ('Параметры КАСКО/Спецтехника', {
            'fields': (
                'key_completeness', 'pts_psm', 'creditor_bank', 
                'usage_purposes', 'telematics_complex', 'anti_theft_systems'
            ),
            'classes': ('collapse',)
        }),
        ('Параметры страхования имущества', {
            'fields': (
                'insurance_territory',
            ),
            'classes': ('collapse',)
        }),
        ('Примечания', {
            'fields': (
                'insurer_note', 'notes',
            )
        }),
        ('Письмо', {
            'fields': (
                'email_subject', 'email_body'
            ),
            'classes': ('collapse',)
        }),
        ('Ручные правки оператора', {
            'fields': ('manual_edits_count', 'get_manual_edits'),
            'classes': ('collapse',)
        }),
        ('Дополнительные данные', {
            'fields': ('additional_data', 'get_attachments_count'),
            'classes': ('collapse',)
        })
    )
    
    # Кастомные методы отображения для времени в московском часовом поясе
    def get_display_name(self, obj):
        """Отображает название заявки с номером ДФА"""
        return obj.get_display_name()
    get_display_name.short_description = 'Название заявки'
    
    def created_at_moscow(self, obj):
        """Отображает время создания в московском часовом поясе"""
        moscow_time = timezone.localtime(obj.created_at)
        return moscow_time.strftime('%d.%m.%Y %H:%M')
    created_at_moscow.short_description = 'Создана (МСК)'
    created_at_moscow.admin_order_field = 'created_at'
    
    def response_deadline_moscow(self, obj):
        """Отображает срок ответа в московском часовом поясе"""
        if obj.response_deadline:
            moscow_time = timezone.localtime(obj.response_deadline)
            return moscow_time.strftime('%d.%m.%Y %H:%M')
        return '-'
    response_deadline_moscow.short_description = 'Срок ответа (МСК)'
    response_deadline_moscow.admin_order_field = 'response_deadline'
    

    
    def get_manual_edits(self, obj):
        """Таблица ручных правок оператора относительно распознанного из Excel."""
        edits = obj.parser_v2_all_edits
        if not edits:
            return 'Ручных правок нет'
        type_labels = {'filled': 'дозаполнено', 'cleared': 'очищено', 'changed': 'исправлено'}
        rows = format_html_join(
            '',
            '<tr><th style="text-align:left;padding-right:12px;">{}</th>'
            '<td style="padding-right:12px;"><del>{}</del></td>'
            '<td style="padding-right:12px;"><strong>{}</strong></td>'
            '<td>{}</td></tr>',
            (
                (
                    edit.get('label', edit.get('field', '')),
                    edit.get('original') or '—',
                    edit.get('modified') or '—',
                    type_labels.get(edit.get('edit_type'), edit.get('edit_type', '')),
                )
                for edit in edits
            ),
        )
        return format_html(
            '<table><thead><tr>'
            '<th style="text-align:left;padding-right:12px;">Поле</th>'
            '<th style="text-align:left;padding-right:12px;">Распознано</th>'
            '<th style="text-align:left;padding-right:12px;">Внёс оператор</th>'
            '<th style="text-align:left;">Тип</th>'
            '</tr></thead><tbody>{}</tbody></table>',
            rows,
        )
    get_manual_edits.short_description = 'Что правил оператор'

    def get_attachments_count(self, obj):
        """Отображает количество вложений с ссылкой на них"""
        count = obj.attachments.count()
        if count > 0:
            url = reverse('admin:insurance_requests_requestattachment_changelist')
            return format_html(
                '<a href="{}?request__id={}">{} файл(ов)</a>',
                url, obj.id, count
            )
        return 'Нет файлов'
    get_attachments_count.short_description = 'Вложения'
    
    # Массовые операции для управления статусами и сроками ответа
    
    def save_model(self, request, obj, form, change):
        if change and settings.FLOW_MAIL_ENABLED:
            from flow_mail import ledger, policy
            before = policy.fields(InsuranceRequest.objects.select_for_update().get(pk=obj.pk))
            super().save_model(request, obj, form, change)
            ledger.after_edit(obj, before)
        else:
            super().save_model(request, obj, form, change)

    def reset_response_deadline(self, request, queryset):
        """Массовая операция: сбросить срок ответа (N рабочих часов от текущего момента)"""
        new_deadline = response_deadline()
        if settings.FLOW_MAIL_ENABLED:
            from django.db import transaction
            from flow_mail import ledger, policy
            updated = 0
            with transaction.atomic():
                for source in queryset.select_for_update().order_by('pk'):
                    before = policy.fields(source)
                    source.response_deadline = new_deadline
                    source.save(update_fields=['response_deadline', 'updated_at'])
                    ledger.after_edit(source, before)
                    updated += 1
        else:
            updated = queryset.update(response_deadline=new_deadline)
        self.message_user(request, f'Срок ответа обновлен для {updated} заявок.')
    reset_response_deadline.short_description = (
        f'Сбросить срок ответа (+{settings.RESPONSE_DEADLINE_WORK_HOURS:g} раб. ч)'
    )


@admin.register(RequestAttachment)
class RequestAttachmentAdmin(admin.ModelAdmin):
    list_display = ['original_filename', 'get_request_display', 'file_type', 'uploaded_at_moscow']
    list_filter = ['file_type', 'uploaded_at']
    search_fields = ['original_filename', 'request__client_name', 'request__dfa_number']
    readonly_fields = ['uploaded_at']
    
    def get_request_display(self, obj):
        """Отображает заявку с ссылкой"""
        url = reverse('admin:insurance_requests_insurancerequest_change', args=[obj.request.id])
        return format_html('<a href="{}">{}</a>', url, obj.request.get_display_name())
    get_request_display.short_description = 'Заявка'
    
    def uploaded_at_moscow(self, obj):
        """Отображает время загрузки в московском часовом поясе"""
        moscow_time = timezone.localtime(obj.uploaded_at)
        return moscow_time.strftime('%d.%m.%Y %H:%M')
    uploaded_at_moscow.short_description = 'Загружено (МСК)'
    uploaded_at_moscow.admin_order_field = 'uploaded_at'


@admin.register(RequestFieldEdit)
class RequestFieldEditAdmin(admin.ModelAdmin):
    list_display = [
        'field_label', 'scope', 'edit_type',
        'original_value', 'modified_value', 'get_request_display', 'edited_by', 'created_at'
    ]
    list_filter = ['scope', 'edit_type', 'edited_by', 'field_name', 'created_at']
    search_fields = [
        'field_name', 'field_label', 'original_value', 'modified_value',
        'request__client_name', 'request__dfa_number'
    ]
    readonly_fields = [
        'request', 'scope', 'edited_by', 'field_name', 'field_label',
        'original_value', 'modified_value', 'edit_type', 'created_at'
    ]

    def get_request_display(self, obj):
        url = reverse('admin:insurance_requests_insurancerequest_change', args=[obj.request_id])
        return format_html('<a href="{}">{}</a>', url, obj.request.get_display_name())
    get_request_display.short_description = 'Заявка'

    def has_add_permission(self, request):
        # Строки создаются при сохранении заявки из превью и сигналом при правке после создания.
        return False
