"""
Генерация писем по шаблонам
"""
from typing import Dict, Any
import logging
from string import Template

from core.constants import ALLIANCE_LEASING_NAME
from insurance_requests.seized import requests_vehicle_term, seized_dfa_number

logger = logging.getLogger(__name__)


class EmailTemplateGenerator:
    """Класс для генерации писем по шаблонам"""

    UPDATE_SUBJECT_PREFIX = 'Изменения · '
    
    # Константы с текстами для каждого сценария франшизы
    FRANCHISE_TEXTS = {
        'none': '',
        'with_franchise': 'Обратите внимание, требуется тариф с франшизой.\n',
        'both_variants': 'Обратите внимание, требуется два варианта тарифа: тариф с франшизой и без франшизы.\n'
    }
    
    # Маппинг типов страхования на расширенные описания для писем
    INSURANCE_TYPE_DESCRIPTIONS = {
    'КАСКО': (
        'по КАСКО. '
    ),
    'страхование спецтехники': (
        'по страхованию спецтехники (максимальный пакет с транспортировкой (погрузкой/выгрузкой) на весь срок '
        'страхования, согласованный ранее с вашим ГО).\n Напоминаем, что риск кражи / угона в ночное время с '
        'неохраняемой стоянки должен быть включен в предложенный тариф. Также должны быть включены риск просадки '
        'грунта, провала дорог или мостов, обвала тоннелей и риск провала под лед, затопления специальной техники, '
        'дополнительного оборудования.\n Просим Вас указать застрахованные риски по предложенному Вами тарифу.\n \n '
    ),
    'страхование имущества': (
        'по страхованию имущества (“полный пакет рисков”). Просим в ответном письме с условиями страхования '
        'указать:\n'
        '1. Есть ли у вас ограничения по выплате страхового возмещения в той степени, в которой предоставление '
        'такого покрытия, возмещение такого убытка или предоставление такой компенсации подвергло бы Страховщика '
        'действиям любых санкций, запретов или ограничений установленных (резолюциями Организации Объединенных '
        'Наций; законами или правилами Европейского союза, Соединенного Королевства Великобритании или Соединенных '
        'Штатов Америки; законодательством РФ, указами Президента РФ и/или иными нормативными подзаконными актами '
        'РФ, принятыми в соответствии с резолюциями СБ ООН, указами Президента РФ и/или иными нормативными '
        'подзаконными актами РФ).\n'
        '2. Просим указать наличие рисков\n'
        '   а) Бой стекол, с указанием включен ли он в данный тариф и данное предложение или требует дополнительной '
        'оплаты – укажите какой.\n'
        '   б) Риск повреждения животными с обязательным указанием, включен ли он в данный тариф и предложение или '
        'требует дополнительной оплаты – укажите какой.'
    ),
    'другое': 'страхованию предмета лизинга.'
}
    
    DEFAULT_TEMPLATE = """Коллеги, добрый день!

Высылаем заявку на расчет ${quote_noun} ${ins_type}${casco_type_ce}
${franshiza_text}${installment_text}${avtozapusk_text}${transportation_text}${construction_work_text}${rnpk_text}${osvr_text}${equipment_assembly_text}
Необходимый период страхования: ${insurance_period_text}.
${lease_term_text}
Просим указать в предложении территорию действия страхового покрытия и имеющиеся территориальные ограничения.

ИНН клиента – ${inn}.
Данные просим вписать в прилагаемую таблицу, с занесением данных за каждый период страхования (по годам). Просим в таблице не использовать формулы, просто заполнить предлагаемые параметры.

Ждем Ваше предложение по страховым суммам и страховым премиям по годам до ${response_time} г. (время московское).

Заранее благодарим.
С Уважением,
ОН-ЛАЙН брокер"""
    
    # Шаблон ответа страховщика V2 (RESPONSE_TEMPLATE_V2_FOR_ALL): письмо отсылает к приложенному шаблону
    # ответа и его блокам вместо просьб «указать РНПК в ответном письме» (решение владельца 2026-10-07)
    RESPONSE_INSTRUCTIONS_V2 = (
        'Данные просим вписать в приложенный шаблон ответа (файл «Ответ страховщика»): по каждому периоду '
        'страхования (по годам), а также блоки, отмеченные «ЗАПОЛНИТЕ», — в том числе необходимость осмотра '
        'предмета лизинга. Ответ без заполненных обязательных блоков не может быть принят. Просим в шаблоне '
        'не использовать формулы.'
    )
    BATCH_INSTRUCTIONS_V2 = (
        '\nКак заполнить шаблоны ответа\n'
        '1. В каждом файле Excel укажите данные за каждый период страхования (по годам).\n'
        '2. Заполните все блоки с отметкой «ЗАПОЛНИТЕ», включая сведения о необходимости осмотра предмета лизинга.\n'
        '3. Вносите значения без формул.\n\n'
        'Без заполненных обязательных блоков мы не сможем принять ответ.'
    )
    RESPONSE_TEMPLATE_V2_REPLACEMENTS = (
        ('Просим указать, будут ли прописаны в полисе риски РНПК.',
         'Будут ли прописаны в полисе риски РНПК — просим указать в приложенном шаблоне ответа (блок «Риски РНПК»).'),
        ('1. Будут ли включены в полис риски РНПК\n',
         '1. Будут ли прописаны в полисе риски РНПК — в приложенном шаблоне ответа (блок «Риски РНПК»)\n'),
        ('Просим Вас указывать, что тарифы даны с расширенными рисками.',
         'Включены ли эти риски в расчёт — просим отметить в приложенном шаблоне ответа (блок «Доп. риски C/E»).'),
        ('требуется страхование монтажных (строительно-монтажных) работ на площадке ЛП по установке оборудования.\n',
         'требуется страхование монтажных (строительно-монтажных) работ на площадке ЛП по установке оборудования. '
         'Страхуете ли Вы монтаж и на каких условиях — просим указать в приложенном шаблоне ответа (блок «СМР»).\n'),
        ('Данные просим вписать в прилагаемую таблицу, с занесением данных за каждый период страхования (по годам). '
         'Просим в таблице не использовать формулы, просто заполнить предлагаемые параметры.',
         RESPONSE_INSTRUCTIONS_V2),
    )

    def __init__(self, template_path: str = None):
        """
        Инициализация генератора шаблонов
        
        Args:
            template_path: Путь к файлу шаблона (опционально)
        """
        self.template = self._load_template(template_path) if template_path else self.DEFAULT_TEMPLATE
    
    def _load_template(self, template_path: str) -> str:
        """Загружает шаблон из файла"""
        try:
            with open(template_path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception as e:
            logger.error(f"Error loading template from {template_path}: {str(e)}")
            return self.DEFAULT_TEMPLATE
    
    def _get_insurance_type_description(self, insurance_type: str) -> str:
        """
        Получить расширенное описание типа страхования
        
        Args:
            insurance_type: Тип страхования
            
        Returns:
            Расширенное описание типа страхования или оригинальное название как fallback
        """
        return self.INSURANCE_TYPE_DESCRIPTIONS.get(insurance_type, insurance_type)
    
    def generate_email_body(self, data: Dict[str, Any], *, batch_common: bool = False) -> str:
        """
        Генерирует текст письма на основе данных заявки
        
        Args:
            data: Словарь с данными заявки
            batch_common: Одно письмо с отдельными шаблонами для всех объектов партии.
            
        Returns:
            Сгенерированный текст письма
        """
        try:
            # Подготавливаем данные для подстановки
            template_data = self._prepare_template_data(data)
            
            # Создаем Template объект и выполняем подстановку
            template = Template(self.template)
            email_body = template.safe_substitute(template_data)
            # Внешний текстовый шаблон мог быть создан до появления нового плейсхолдера.
            assembly = template_data['equipment_assembly_text']
            if assembly and 'Монтаж/демонтаж спецтехники.' not in email_body:
                marker = 'Заранее благодарим.'
                if marker in email_body:
                    email_body = email_body.replace(marker, assembly + '\n' + marker, 1)
                else:
                    email_body += '\n\n' + assembly
            for key, marker in (('rnpk_text', 'РНПК'), ('osvr_text', 'ОСВР')):
                conditional = template_data[key]
                if conditional and marker not in email_body:
                    anchor = 'Заранее благодарим.'
                    if anchor in email_body:
                        email_body = email_body.replace(anchor, conditional + '\n' + anchor, 1)
                    else:
                        email_body += '\n\n' + conditional
            email_body = self._apply_response_template_v2(
                email_body, enabled=template_data['response_template_v2'])
            if template_data['response_template_v2'] and (data.get('item_count') or 0) > 1:
                email_body = self._batch_response_text(email_body, batch_common)
            if data.get('is_pledged_property'):
                email_body = self._add_pledge_terms(email_body, data)
            else:
                paragraphs = []
                if data.get('insured_party') == 'lessor':
                    paragraphs.append(self._lessor_notice(data))
                    if not data.get('is_seized_property'):
                        email_body = email_body.replace('ИНН клиента –', 'ИНН лизингополучателя –', 1)
                if data.get('is_seized_property'):
                    paragraphs.append('Запрос относится к страхованию изъятого имущества.')
                    email_body = (
                        email_body.replace('осмотра предмета лизинга', 'осмотра изъятого имущества')
                        .replace(' от поставщика к лизингополучателю.', '.')
                        .replace('на площадке ЛП по установке', 'на площадке по установке')
                    )
                if paragraphs:
                    email_body = self._after_greeting(email_body, '\n\n'.join(paragraphs))
            
            # Только после всех подстановок, чтобы сохранить текст сотрудника дословно.
            note = (data.get('insurer_note') or '').strip()
            if note:
                label = 'Примечание к заявке'
                if (data.get('item_count') or 0) > 1 and data.get('item_no'):
                    label += f" (объект № {data['item_no']})"
                block = f'{label}:\n{note}'
                marker = 'Необходимый период страхования:'
                if marker in email_body:
                    email_body = email_body.replace(marker, block + '\n\n' + marker, 1)
                else:
                    email_body += '\n\n' + block

            logger.info("Email body generated successfully")
            return email_body
            
        except Exception as e:
            logger.error(f"Error generating email body: {str(e)}")
            raise

    @staticmethod
    def _lessor_notice(data):
        operation = ''
        if not data.get('is_seized_property'):
            operation = {
                'КАСКО': ' Лизингополучатель является эксплуатантом транспортного средства.',
                'страхование спецтехники': ' Лизингополучатель является эксплуатантом спецтехники.',
            }.get(data.get('insurance_type'), '')
        return (
            f'Обращаем особое внимание, что страхователем по данному договору страхования выступает '
            f'{ALLIANCE_LEASING_NAME}.{operation} Просим подготовить страховое предложение с учетом данного условия.'
        )

    @staticmethod
    def _after_greeting(body, notice):
        greeting, separator, content = body.partition('\n\n')
        if separator:
            return f'{greeting}{separator}{notice}\n\n{content}'
        return f'{notice}\n\n{body}'

    @staticmethod
    def _add_pledge_terms(body, data):
        body = (
            body.replace('предмета лизинга', 'залогового имущества')
            .replace('лизинговое имущество относится', 'залоговое имущество относится')
            .replace(' от поставщика к лизингополучателю.', '.')
            .replace('на площадке ЛП', 'на площадке клиента')
        )
        client = data.get('client_name') or 'не указан'
        owner = data.get('pledge_owner_name') or client
        dfa = data.get('dfa_number') or 'не указан'
        holder = ALLIANCE_LEASING_NAME if data.get('insured_party') == 'lessor' else client
        lines = [
            f'{ALLIANCE_LEASING_NAME} планирует принять указанное имущество в залог в обеспечение договора лизинга {dfa}.',
            f'Собственник на начало страхования — {owner}.',
            f'Страхователь — {holder}.',
            f'Выгодоприобретатель — {ALLIANCE_LEASING_NAME}.',
        ]
        if data.get('insured_party') == 'lessor':
            lines.insert(0, lines.pop(2))
        if data.get('request_insurance_sum_from_insurers'):
            lines.append(
                'Просим указать страховую сумму, по которой ваша страховая компания '
                'готова принять указанное имущество на страхование.'
            )
        return EmailTemplateGenerator._after_greeting(body, '\n'.join(lines))
    
    def _apply_response_template_v2(self, email_body: str, enabled: bool = None) -> str:
        """При включённом шаблоне ответа V2 — ссылка на приложенный шаблон вместо просьб ответить письмом."""
        from django.conf import settings

        if enabled is None:
            enabled = getattr(settings, 'RESPONSE_TEMPLATE_V2_FOR_ALL', False)
        if not enabled:
            return email_body
        for old, new in self.RESPONSE_TEMPLATE_V2_REPLACEMENTS:
            email_body = email_body.replace(old, new)
        return email_body

    @classmethod
    def _batch_response_text(cls, body, common):
        # Файлы партии начинаются с номера объекта. Примечания сотрудника добавляются позже.
        if not common:
            return body.replace('файл «Ответ страховщика»', 'файл Excel с номером объекта').replace(
                'в приложенном Excel-файле «Ответ страховщика»', 'в приложенном шаблоне ответа')
        return (
            body.replace(cls.RESPONSE_INSTRUCTIONS_V2, cls.BATCH_INSTRUCTIONS_V2)
            .replace('в приложенном шаблоне ответа', 'в каждом шаблоне ответа')
            .replace('в приложенном Excel-файле «Ответ страховщика»', 'в каждом шаблоне ответа')
            .replace('в поле «Примечание» шаблона ответа', 'в поле «Примечание» каждого шаблона ответа')
        )

    def _get_franchise_text(self, franchise_type: str) -> str:
        """
        Возвращает текст о франшизе в зависимости от типа
        
        Args:
            franchise_type: Тип франшизы ('none', 'with_franchise', 'both_variants')
        
        Returns:
            Соответствующий текст для письма
        """
        return self.FRANCHISE_TEXTS.get(franchise_type, '')
    
    def _prepare_template_data(self, data: Dict[str, Any]) -> Dict[str, str]:
        """
        Подготавливает данные для подстановки в шаблон
        
        Args:
            data: Исходные данные заявки
            
        Returns:
            Подготовленные данные для шаблона
        """
        # Форматируем время ответа в московском часовом поясе
        response_time = self._format_response_deadline_for_email(data)
        
        # Получаем расширенное описание типа страхования
        insurance_type = data.get('insurance_type', 'КАСКО')
        insurance_description = self._get_insurance_type_description(insurance_type)
        attachment = data.get('is_attachment_equipment')
        if attachment:
            insurance_description = (
                'по Правилам страхования навесного оборудования спецтехники. '
                'Просим Вас указать перечень рисков, включенных в предложенный тариф. '
                'Перечень рисков укажите в поле «Примечание» шаблона ответа.'
            )
        
        # Получаем текстовое описание периода страхования
        insurance_period_text = self._format_insurance_period_text(data)
        
        # Базовые данные
        from django.conf import settings

        response_template_v2 = data.get(
            'response_template_v2', getattr(settings, 'RESPONSE_TEMPLATE_V2_FOR_ALL', False))
        template_data = {
            'ins_type': insurance_description,
            'quote_noun': 'тарифа' if attachment else 'тарифов',
            'inn': data.get('inn', '[ИНН не указан]'),
            'insurance_period_text': insurance_period_text,
            'lease_term_text': self._format_lease_term_text(data),
            'response_time': response_time,
            'response_template_v2': response_template_v2,
        }
        
        # Условные блоки текста
        franchise_type = data.get('franchise_type', 'none')
        # Варианты из to_dict: [«без франшизы», «с франшизой 30 000 руб.», …]; размер известен,
        # если хотя бы один вариант «с франшизой» содержит число.
        variants = [v for v in (data.get('franchise_variants') or []) if v]
        with_amounts = [v for v in variants if v.startswith('с франшизой ')]
        if franchise_type in ('both_variants', 'with_franchise') and with_amounts:
            lines = [v.replace('с франшизой ', 'с франшизой = ', 1) for v in variants]
            if len(lines) == 1:
                template_data['franshiza_text'] = f'Обратите внимание, требуется тариф {lines[0]}\n'
            else:
                numbered = ';\n'.join(f'{i}) {line}' for i, line in enumerate(lines, 1))
                template_data['franshiza_text'] = (
                    f'Обратите внимание, требуется {len(lines)} {"варианта" if len(lines) < 5 else "вариантов"} тарифа:\n'
                    f'{numbered}\n'
                )
        elif franchise_type == 'both_variants':
            template_data['franshiza_text'] = self._get_franchise_text('both_variants')
        elif franchise_type == 'with_franchise':
            template_data['franshiza_text'] = self._get_franchise_text('with_franchise')
        else:
            template_data['franshiza_text'] = self._get_franchise_text('none')
        
        template_data['installment_text'] = (
            'Обратите внимание, требуется рассрочка платежа.\n'
            if data.get('has_installment') else ''
        )
        
        template_data['avtozapusk_text'] = (
            'Обратите внимание, у предмета лизинга имеется автозапуск.\n'
            if requests_vehicle_term(data, 'has_autostart') else ''
        )
        
        template_data['casco_type_ce'] = (
            'Обратите внимание, что лизинговое имущество относится к категории'
        ' C/E и требуется страхование с доп. рисками:\n'
        '- страхование вне дорог общего пользования,\n'
        '- провал грунта,\n'
        '- переворот\n'
        '- опрокидывание. \n'
        'Просим Вас указывать, что тарифы даны с расширенными рисками.'
            if requests_vehicle_term(data, 'has_casco_ce') else ''
        )
        
        # Transportation and construction work parameters
        if data.get('has_transportation'):
            base_line = (
                'Обратите внимание, требуется страхование перевозки '
                '(с погрузкой, выгрузкой) от поставщика к лизингополучателю.'
            )
            route_parts = []
            departure = (data.get('transportation_departure') or '').strip()
            destination = (data.get('transportation_destination') or '').strip()
            if departure:
                route_parts.append(f'пункт отправления — {departure}')
            if destination:
                route_parts.append(f'пункт назначения — {destination}')
            days = data.get('transportation_days')
            if days:
                route_parts.append(f'ориентировочный срок перевозки — {days} дн')
            if route_parts:
                base_line = base_line + ' ' + '; '.join(route_parts) + '.'
            template_data['transportation_text'] = base_line + '\n'
        else:
            template_data['transportation_text'] = ''
        
        from summaries.response_sections import requested_risks
        risks = requested_risks(data)
        if risks['rnpk']:
            template_data['rnpk_text'] = (
                'Будут ли прописаны в полисе риски РНПК — просим указать в приложенном шаблоне ответа '
                '(блок «Риски РНПК»).\n'
                if response_template_v2 else
                'Просим указать в ответном письме, будут ли прописаны в полисе риски РНПК.\n'
            )
        else:
            template_data['rnpk_text'] = ''

        template_data['osvr_text'] = ''
        if risks['osvr']:
            template_data['osvr_text'] = (
                'Просим указать, включены ли в расчёт риски ОСВР, — в приложенном шаблоне ответа '
                '(блок «Риски ОСВР»). Если ОСВР предлагается отдельным вариантом — дайте его во втором варианте.\n'
                if response_template_v2 else
                'Просим указать в ответном письме, включены ли в расчёт риски ОСВР. '
                'Если ОСВР предлагается отдельным вариантом — дайте его во втором варианте.\n'
            )

        template_data['construction_work_text'] = (
            'Обратите внимание, требуется страхование монтажных (строительно-монтажных) работ на площадке ЛП по установке оборудования.\n'
            if data.get('has_construction_work') else ''
        )

        template_data['equipment_assembly_text'] = ''
        if insurance_type == 'страхование спецтехники':
            from django.conf import settings

            template_data['equipment_assembly_text'] = (
                '\nМонтаж/демонтаж спецтехники.\n\n'
                'Просим предусмотреть страховое покрытие на случай повреждения или гибели застрахованной '
                'спецтехники в процессе её монтажа, демонтажа, сборки и разборки.\n\n'
                'Просим указать статус покрытия. При страховании за дополнительную плату тариф, премия, '
                'порядок начисления и дополнительные условия указываются при наличии информации. '
                'Доплату не включайте в премию по годам.\n'
            )
            if data.get('response_template_v2', getattr(settings, 'RESPONSE_TEMPLATE_V2_FOR_ALL', False)):
                template_data['equipment_assembly_text'] += (
                    'Просим заполнить блок «Монтаж/демонтаж спецтехники» в приложенном Excel-файле '
                    '«Ответ страховщика».\n'
                )
        
        if attachment and template_data['casco_type_ce']:
            template_data['casco_type_ce'] = '\n' + template_data['casco_type_ce']
        return template_data
    
    def _format_lease_term_text(self, data: Dict[str, Any]) -> str:
        """«Срок договора лизинга: с 20.09.2024 по 20.12.2028 (4 г. 3 мес.).» или пусто."""
        start = (data.get('lease_start_date') or '').strip()
        end = (data.get('lease_end_date') or '').strip()
        if not start and not end:
            return ''
        span = ' '.join(part for part in (f'с {start}' if start else '', f'по {end}' if end else '') if part)
        duration = (data.get('lease_duration') or '').strip()
        return f"Срок договора лизинга: {span}{f' ({duration})' if duration else ''}.\n"

    def _format_insurance_period_text(self, data: Dict[str, Any]) -> str:
        """
        Форматирует период страхования для использования в email.
        Поддерживает только стандартизированные варианты.
        """
        insurance_period = data.get('insurance_period', '').strip()
        
        if insurance_period in ['1 год', 'на весь срок лизинга']:
            return insurance_period
        
        return "не указан"

    def _format_response_deadline_for_email(self, data: Dict[str, Any]) -> str:
        """
        Форматирует срок ответа для использования в email с московским временем.
        
        Args:
            data: Данные заявки
            
        Returns:
            Отформатированный срок ответа в московском времени
        """
        response_deadline = data.get('response_deadline')
        
        if not response_deadline:
            return '[дата не указана]'
        
        # Если это строка, возвращаем как есть (уже отформатировано в to_dict)
        if isinstance(response_deadline, str):
            return response_deadline
        
        # Если это datetime объект, форматируем в московском времени
        try:
            from django.utils import timezone
            import pytz
            
            moscow_tz = pytz.timezone('Europe/Moscow')
            if hasattr(response_deadline, 'astimezone'):
                moscow_time = response_deadline.astimezone(moscow_tz)
                return moscow_time.strftime('%H:%M %d.%m.%Y г.')
            else:
                return str(response_deadline)
        except Exception as e:
            logger.warning(f"Error formatting response deadline: {e}")
            return str(response_deadline)
    
    def generate_subject(self, data: Dict[str, Any], sequence_number: int = None) -> str:
        """
        Генерирует тему письма по шаблону "заявка ДФА - Филиал - Информация о предмете лизинга - срок страхования"
        
        Args:
            data: Данные заявки
            sequence_number: Порядковый номер письма (устарел, игнорируется для обратной совместимости)
            
        Returns:
            Тема письма
        """
        # Получаем значения с fallback для пустых/None значений
        dfa_number = data.get('dfa_number') or 'ДФА не указан'
        branch = data.get('branch') or 'Филиал не указан'
        if data.get('is_seized_property'):
            dfa_number = seized_dfa_number(dfa_number)
        pledged = data.get('is_pledged_property')
        default_object = 'Объект страхования не указан' if pledged else 'Предмет лизинга не указан'
        object_display_name = data.get('object_display_name') or default_object
        
        # Получаем срок страхования с fallback значением
        insurance_period = data.get('insurance_period')
        if insurance_period:
            insurance_period = insurance_period.strip()
            # Проверяем, что это один из допустимых стандартизированных значений
            if insurance_period not in ['1 год', 'на весь срок лизинга']:
                insurance_period = 'не указан'
        else:
            insurance_period = 'не указан'
        
        # Ограничиваем длину информации о предмете лизинга для темы письма
        if len(object_display_name) > 50:
            object_display_name = object_display_name[:47] + '...'
        
        # Логируем использование устаревшего параметра для отладки
        if sequence_number is not None:
            logger.debug(f"sequence_number parameter is deprecated and ignored: {sequence_number}")
        
        attachment = data.get('is_attachment_equipment')
        if pledged:
            marker = ' — навесное оборудование' if attachment else ''
            prefix = f'заявка — залог к {dfa_number}{marker}'
        elif attachment:
            prefix = f'Заявка — навесное оборудование — ДФА {dfa_number}'
        else:
            prefix = f'заявка {dfa_number}'
        separator = ' — ' if pledged or attachment else ' - '
        if (data.get('item_count') or 0) > 1 and data.get('item_no'):
            prefix += f" · объект {data['item_no']} из {data['item_count']}"
            # Резервируем место для обновления. Сначала сокращаем филиал, затем название объекта.
            fixed = separator.join((prefix, '', '', insurance_period))
            available = 255 - len(self.UPDATE_SUBJECT_PREFIX) - len(fixed)
            branch_limit = max(12, available - len(object_display_name))
            if len(branch) > branch_limit:
                branch = branch[:branch_limit - 1].rstrip() + '…'
            object_limit = available - len(branch)
            if len(object_display_name) > object_limit:
                object_display_name = object_display_name[:max(0, object_limit - 1)].rstrip() + '…'
        return separator.join((prefix, branch, object_display_name, insurance_period))
