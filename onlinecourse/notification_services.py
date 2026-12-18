# onlinecourse/notification_services.py — вся логика уведомлений (views и сигналы остаются тонкими)
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from .models import Enrollment, Notification

log = logging.getLogger(__name__)
K = Notification.Kind
ES = Notification.EmailStatus
CONFIRM_SALT = 'onlinecourse.email-confirm'
CONFIRM_MAX_AGE = 3 * 24 * 3600
MAX_RECIPIENTS = 500

ACTION_LABELS = {
    'registration': 'Подтвердить e-mail', 'payment': 'Открыть платёж', 'submission': 'Открыть работу',
    'certificate': 'Открыть сертификат', 'moderation': 'Открыть отзыв', 'reminder': 'Продолжить обучение',
    'message': 'Открыть на сайте',
}


def _url(name, *args):
    try:
        return reverse(f'onlinecourse:{name}', args=args)
    except NoReverseMatch:
        return ''


def _abs_url(path):
    if not path or path.startswith('http'):
        return path
    return getattr(settings, 'SITE_URL', '').rstrip('/') + path


def _name(user):
    return user.get_full_name() or user.username


def _money(value):
    return format(value.normalize(), 'f') if value else '0'


def _ts(dt):
    return int(dt.timestamp()) if dt else 0


def unread_count(user):
    return Notification.objects.filter(user=user, is_read=False).count()


def notify(user, kind, title, text='', *, url='', sender=None, email=True, dedupe_key=None):
    if user is None or not getattr(user, 'is_active', False):
        return None
    wants_email = bool(email and user.email)
    try:
        with transaction.atomic():
            n = Notification.objects.create(
                user=user, sender=sender, kind=kind, title=title[:200], text=text, url=url[:300],
                email_status=ES.PENDING if wants_email else ES.NONE, dedupe_key=dedupe_key,
            )
    except IntegrityError:
        return None
    if wants_email:
        transaction.on_commit(lambda: dispatch_email(n.pk))
    return n


def dispatch_email(notification_id):
    if getattr(settings, 'NOTIFICATIONS_EMAIL_ASYNC', False):
        try:
            from .tasks import send_notification_email_task
            send_notification_email_task.delay(notification_id)
            return
        except Exception:
            log.warning('Celery недоступен, письмо %s отправляется синхронно', notification_id, exc_info=True)
    send_email_now(notification_id)


def send_email_now(notification_id, raise_errors=False):
    n = Notification.objects.select_related('user').filter(pk=notification_id).first()
    if n is None or n.email_status not in (ES.PENDING, ES.FAILED) or not n.user.email:
        return False
    try:
        context = {
            'title': n.title, 'text': n.text, 'site_name': getattr(settings, 'SITE_NAME', 'Онлайн-курсы'),
            'action_url': _abs_url(n.url), 'action_label': ACTION_LABELS.get(n.kind, 'Открыть'),
            'user': n.user,
        }
        subject = ' '.join(n.title.split())[:150]  # без переводов строк (защита заголовков)
        message = EmailMultiAlternatives(
            subject, render_to_string('emails/notification.txt', context),
            getattr(settings, 'DEFAULT_FROM_EMAIL', None), [n.user.email],
        )
        message.attach_alternative(render_to_string('emails/notification.html', context), 'text/html')
        message.send()
    except Exception as exc:
        log.exception('Не удалось отправить письмо %s', notification_id)
        n.email_status, n.email_error = ES.FAILED, str(exc)[:250]
        n.save(update_fields=['email_status', 'email_error'])
        if raise_errors:
            raise
        return False
    n.email_status, n.email_error = ES.SENT, ''
    n.save(update_fields=['email_status', 'email_error'])
    return True


def notify_registration(user):
    token = signing.dumps({'uid': user.pk, 'email': user.email}, salt=CONFIRM_SALT)
    return notify(
        user, K.REGISTRATION, 'Подтвердите регистрацию',
        f'Здравствуйте, {_name(user)}! Вы зарегистрировались на платформе. '
        'Нажмите кнопку ниже, чтобы подтвердить e-mail. Ссылка действует 3 дня.',
        url=_url('email_confirm', token), dedupe_key=f'registration-{user.pk}',
    )


def read_confirm_token(token):
    try:
        data = signing.loads(token, salt=CONFIRM_SALT, max_age=CONFIRM_MAX_AGE)
    except signing.BadSignature:
        return None
    user = get_user_model().objects.filter(pk=data.get('uid'), email=data.get('email')).first()
    return user


def notify_payment_paid(payment):
    order = payment.order
    amount = f'{_money(order.amount)} {order.currency}'
    link = _url('payment_detail', payment.pk)
    notify(order.student, K.PAYMENT, 'Оплата прошла',
           f'Курс «{order.course_title}» оплачен: {amount}. Вы записаны на курс.',
           url=link, dedupe_key=f'payment-paid-{payment.pk}')
    course = order.course
    if course and course.author_id:  # учитель видит продажу на сайте (письмо не шлём: это шум)
        notify(course.author, K.PAYMENT, 'Новая покупка курса',
               f'{_name(order.student)} купил(а) «{order.course_title}» ({amount}).',
               url=link, email=False, dedupe_key=f'payment-sale-{payment.pk}')


def notify_payment_failed(payment):
    order = payment.order
    link = _url('order_create', order.course.slug) if order.course else _url('my_payments')
    notify(order.student, K.PAYMENT, 'Оплата не прошла',
           f'Платёж за курс «{order.course_title}» не прошёл. Деньги не списаны. Можно попробовать ещё раз.',
           url=link, dedupe_key=f'payment-failed-{payment.pk}')


def notify_submission_submitted(submission):
    assignment = submission.assignment
    course = assignment.lesson.module.course
    notify(course.author, K.SUBMISSION, 'Новая работа на проверку',
           f'{_name(submission.student)} сдал(а) «{assignment.title}» (курс «{course.course_name}»).',
           url=_url('submission_grade', submission.pk), email=False,
           dedupe_key=f'submission-submitted-{submission.pk}-{_ts(submission.submitted_at)}')


def notify_submission_graded(submission):
    assignment = submission.assignment
    if submission.status == submission.Status.RETURNED:
        title = 'Работа возвращена на доработку'
        text = f'Задание «{assignment.title}»: нужны исправления.'
    else:
        title = 'Работа проверена'
        text = f'Задание «{assignment.title}»: оценка {submission.grade} из {assignment.max_score}.'
    if submission.commentary:
        text += f'\n\nКомментарий учителя: {submission.commentary}'
    notify(submission.student, K.SUBMISSION, title, text,
           url=_url('assignment_view', assignment.pk), sender=submission.graded_by,
           dedupe_key=f'submission-graded-{submission.pk}-{_ts(submission.graded_at)}')


def notify_certificate_ready(certificate):
    notify(certificate.student, K.CERTIFICATE, 'Сертификат готов',
           f'Вам выдан сертификат по курсу «{certificate.course_title}». Его можно скачать на сайте.',
           url=_url('certificate_detail', certificate.pk), sender=certificate.issued_by,
           dedupe_key=f'certificate-ready-{certificate.pk}')


def notify_review_decision(review):
    if review.status == review.Status.BLOCKED:
        title = 'Ваш отзыв скрыт модератором'
        text = f'Отзыв о курсе «{review.course.course_name}» скрыт.'
        if review.moderation_note:
            text += f'\n\nПричина: {review.moderation_note}'
    else:
        title = 'Ваш отзыв снова опубликован'
        text = f'Отзыв о курсе «{review.course.course_name}» опубликован.'
    notify(review.student, K.MODERATION, title, text, url=_url('review_detail', review.pk),
           sender=review.moderated_by,
           dedupe_key=f'review-{review.status}-{review.pk}-{_ts(review.moderated_at)}')


def send_manual(sender, recipients, title, text, send_email=True):
    count = 0
    for user in recipients[:MAX_RECIPIENTS]:
        if notify(user, K.MESSAGE, title, text, sender=sender, email=send_email):
            count += 1
    return count


def send_inactivity_reminders(now=None, days=7):
    User = get_user_model()
    now = now or timezone.now()
    cutoff = now - timedelta(days=days)
    recent = Notification.objects.filter(kind=K.REMINDER, created_at__gte=cutoff).values('user_id')
    students = (
        User.objects.filter(role=User.Roles.STUDENT, is_active=True, enrollments__status=Enrollment.Status.ACTIVE)
        .filter(Q(last_login__lt=cutoff) | Q(last_login__isnull=True, date_joined__lt=cutoff))
        .exclude(pk__in=recent).distinct()
    )
    year, week, _ = now.isocalendar()
    sent = 0
    for user in students.iterator():
        titles = list(Enrollment.objects.filter(student=user, status=Enrollment.Status.ACTIVE)
                      .values_list('course__course_name', flat=True)[:3])
        text = (f'Здравствуйте, {_name(user)}! Вы давно не заходили на платформу. '
                f'Ваши курсы ждут: {", ".join(titles)}. Продолжите обучение сегодня.')
        if notify(user, K.REMINDER, 'Мы скучаем по вам', text, url=_url('my_enrollments'),
                  dedupe_key=f'reminder-{user.pk}-{year}-W{week}'):
            sent += 1
    return sent
