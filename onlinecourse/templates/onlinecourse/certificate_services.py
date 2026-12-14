# onlinecourse/certificate_services.py — выдача сертификата и создание PDF в фоне
import io
import logging
import threading
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from onlinecourse.models import Certificate

logger = logging.getLogger(__name__)


def display_name(user):
    return (user.get_full_name() or '').strip() or user.username


def build_verify_url(base_url, certificate):
    """Полная ссылка на публичную страницу проверки (она же попадает в QR-код на PDF)."""
    path = reverse('onlinecourse:certificate_verify', kwargs={'number': certificate.unique_number})
    return base_url.rstrip('/') + path


# ------------------------------------------------------------------ выдача

def issue_certificate(*, student, course, issued_by, base_url):
    """
    Создаёт запись и запускает создание PDF в фоне. Возвращает (certificate, created).
    Повторная выдача того же курса тому же студенту ничего не создаёт.
    Эту функцию можно вызвать и автоматически — например, когда студент завершил курс.
    """
    certificate, created = Certificate.objects.get_or_create(
        student=student, course=course,
        defaults={
            'student_name': display_name(student),  # снимок ФИО
            'course_title': course.course_name,  # снимок названия курса
            'issued_by': issued_by,
        },
    )
    if created:
        schedule_generation(certificate.pk, base_url)
    return certificate, created


def regenerate_certificate(certificate, base_url):
    """Повторное создание PDF (после ошибки или если процесс завис)."""
    certificate.status = Certificate.Status.PENDING
    certificate.error = ''
    certificate.save(update_fields=['status', 'error'])
    schedule_generation(certificate.pk, base_url)


# ------------------------------------------------------------------ фон

def schedule_generation(certificate_pk, base_url):
    """
    Запускает создание PDF в отдельном потоке — пользователь не ждёт ответа.
    on_commit: поток стартует только когда запись уже сохранена в базе.
    Для боевого сервера лучше очередь задач (Celery, Django-Q), логика та же.
    """

    def start():
        threading.Thread(target=_run, args=(certificate_pk, base_url), daemon=True).start()

    transaction.on_commit(start)


def _run(certificate_pk, base_url):
    try:
        generate_certificate_pdf(certificate_pk, base_url)
    finally:
        connection.close()  # поток открыл своё подключение к базе — закрываем его


def generate_certificate_pdf(certificate_pk, base_url):
    certificate = Certificate.objects.select_related('course__author', 'issued_by').get(pk=certificate_pk)
    try:
        data = render_pdf(certificate, build_verify_url(base_url, certificate))

        if certificate.file:  # при повторной генерации убираем старый файл
            certificate.file.delete(save=False)
        certificate.file.save(f'certificate-{certificate.unique_number}.pdf', ContentFile(data), save=False)

        certificate.status = Certificate.Status.READY
        certificate.error = ''
        certificate.generated_at = timezone.now()
    except Exception as exc:  # noqa: BLE001 — любая ошибка должна попасть в статус, а не потеряться в потоке
        logger.exception('Не удалось создать PDF сертификата %s', certificate_pk)
        certificate.status = Certificate.Status.FAILED
        certificate.error = str(exc)[:500]
    certificate.save()


# ------------------------------------------------------------------ PDF (ReportLab)

_fonts_ready = False


def _register_fonts():
    """
    Стандартные шрифты PDF не содержат кириллицы, поэтому нужен TTF-шрифт.
    Ищем по порядку: папка fonts/ проекта, Windows (Arial), Linux (DejaVu).
    """
    global _fonts_ready
    if _fonts_ready:
        return
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    base = Path(settings.BASE_DIR)
    candidates = [
        (base / 'fonts' / 'DejaVuSans.ttf', base / 'fonts' / 'DejaVuSans-Bold.ttf'),
        (Path('C:/Windows/Fonts/arial.ttf'), Path('C:/Windows/Fonts/arialbd.ttf')),
        (Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
         Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf')),
    ]
    for regular, bold in candidates:
        if regular.exists():
            pdfmetrics.registerFont(TTFont('CertFont', str(regular)))
            pdfmetrics.registerFont(TTFont('CertFont-Bold', str(bold if bold.exists() else regular)))
            _fonts_ready = True
            return
    raise RuntimeError(
        'Не найден шрифт с кириллицей. Положите DejaVuSans.ttf и DejaVuSans-Bold.ttf '
        'в папку fonts/ рядом с manage.py.'
    )


def render_pdf(certificate, verify_url):
    """Рисует сертификат (A4, альбомная) и возвращает байты PDF: ФИО, курс, дата, номер, QR-код."""
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    _register_fonts()
    width, height = landscape(A4)
    center = width / 2
    max_text_width = width - 70 * mm

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width, height))
    pdf.setTitle(f'Сертификат {certificate.unique_number}')

    # --- фон и рамка ---
    pdf.setFillColorRGB(0.98, 0.98, 1.0)
    pdf.rect(0, 0, width, height, stroke=0, fill=1)
    pdf.setStrokeColorRGB(0.36, 0.31, 0.94)
    pdf.setLineWidth(6)
    pdf.rect(12 * mm, 12 * mm, width - 24 * mm, height - 24 * mm)
    pdf.setLineWidth(1.2)
    pdf.rect(17 * mm, 17 * mm, width - 34 * mm, height - 34 * mm)

    # --- заголовок ---
    pdf.setFillColorRGB(0.17, 0.17, 0.27)
    pdf.setFont('CertFont-Bold', 44)
    pdf.drawCentredString(center, height - 52 * mm, 'СЕРТИФИКАТ')
    pdf.setFillColorRGB(0.42, 0.45, 0.5)
    pdf.setFont('CertFont', 14)
    pdf.drawCentredString(center, height - 66 * mm, 'Настоящим подтверждается, что')

    # --- ФИО (шрифт уменьшается, если имя длинное) ---
    name = certificate.student_name
    size = 36
    while size > 14 and stringWidth(name, 'CertFont-Bold', size) > max_text_width:
        size -= 1
    pdf.setFillColorRGB(0.36, 0.31, 0.94)
    pdf.setFont('CertFont-Bold', size)
    pdf.drawCentredString(center, height - 88 * mm, name)
    half = min(stringWidth(name, 'CertFont-Bold', size) / 2 + 10 * mm, max_text_width / 2)
    pdf.setStrokeColorRGB(0.8, 0.8, 0.9)
    pdf.setLineWidth(1)
    pdf.line(center - half, height - 92 * mm, center + half, height - 92 * mm)

    # --- курс ---
    pdf.setFillColorRGB(0.42, 0.45, 0.5)
    pdf.setFont('CertFont', 14)
    pdf.drawCentredString(center, height - 104 * mm, 'успешно завершил(а) онлайн-курс')
    pdf.setFillColorRGB(0.17, 0.17, 0.27)
    pdf.setFont('CertFont-Bold', 24)
    y = height - 118 * mm
    for line in simpleSplit(certificate.course_title, 'CertFont-Bold', 24, max_text_width)[:3]:
        pdf.drawCentredString(center, y, line)
        y -= 10 * mm

    # --- дата и номер (слева внизу) ---
    pdf.setFillColorRGB(0.17, 0.17, 0.27)
    pdf.setFont('CertFont', 12)
    pdf.drawString(27 * mm, 42 * mm, f'Дата выдачи: {certificate.issued_at:%d.%m.%Y}')
    pdf.drawString(27 * mm, 35 * mm, f'Номер: {certificate.unique_number}')
    pdf.setFont('CertFont', 8)
    pdf.setFillColorRGB(0.42, 0.45, 0.5)
    pdf.drawString(27 * mm, 27 * mm, 'Проверка подлинности:')
    pdf.drawString(27 * mm, 23 * mm, verify_url[:90])

    # --- подпись (по центру внизу) ---
    signer = certificate.issued_by or (certificate.course.author if certificate.course else None)
    pdf.setStrokeColorRGB(0.5, 0.5, 0.6)
    pdf.line(center - 35 * mm, 38 * mm, center + 35 * mm, 38 * mm)
    pdf.setFillColorRGB(0.42, 0.45, 0.5)
    pdf.setFont('CertFont', 10)
    pdf.drawCentredString(center, 33 * mm, display_name(signer) if signer else 'Преподаватель')

    # --- QR-код (справа внизу) ---
    qr = QrCodeWidget(verify_url)
    x1, y1, x2, y2 = qr.getBounds()
    box = 30 * mm
    drawing = Drawing(box, box, transform=[box / (x2 - x1), 0, 0, box / (y2 - y1), 0, 0])
    drawing.add(qr)
    renderPDF.draw(drawing, pdf, width - 27 * mm - box, 24 * mm)

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
