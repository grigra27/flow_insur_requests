"""PDF rendering with the project's Cyrillic fonts and logo."""
import os
from io import BytesIO

from django.template.loader import render_to_string

CORE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(CORE_DIR, 'fonts')
BRAND_DIR = os.path.join(CORE_DIR, 'brand')


def _link_callback(uri: str, rel: str) -> str:
    """Резолвит ссылки шаблона (шрифты, логотип) в абсолютные пути файловой системы."""
    for prefix, directory in (('fonts/', FONT_DIR), ('brand/', BRAND_DIR)):
        if uri.startswith(prefix):
            path = os.path.join(directory, os.path.basename(uri))
            if os.path.exists(path):
                return path
    return uri


def render_pdf(template_name, context):
    from xhtml2pdf import pisa

    buffer = BytesIO()
    status = pisa.CreatePDF(
        src=render_to_string(template_name, context), dest=buffer,
        link_callback=_link_callback, encoding='utf-8',
    )
    if status.err:
        raise RuntimeError(f'xhtml2pdf вернул {status.err} ошибок при генерации PDF')
    return buffer.getvalue()
