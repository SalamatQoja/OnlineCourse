from celery import shared_task

from .notification_services import send_email_now, send_inactivity_reminders
from .payment_services import cancel_expired_orders


@shared_task
def cancel_expired_orders_task():
    return cancel_expired_orders()


@shared_task(bind=True, max_retries=3)
def send_notification_email_task(self, notification_id):
    try:
        send_email_now(notification_id, raise_errors=True)
    except Exception as exc:
        if self.request.retries >= self.max_retries:
            return    # статус уже FAILED, ошибка видна в журнале отправленных
        raise self.retry(exc=exc, countdown=60 * 2 ** self.request.retries)


@shared_task
def send_inactivity_reminders_task():
    return send_inactivity_reminders()

