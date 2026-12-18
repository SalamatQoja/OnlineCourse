import logging
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Enrollment, Order, ORDER_TTL, Payment, PaymentEvent, PromoCode, PromoCodeUsage
from .payment_providers import ProviderUnavailable, get_provider
from .promo_services import PromoError, calc_discount, check_promo, release_promo

log = logging.getLogger(__name__)
OS, PS = Order.Status, Payment.Status


class PurchaseError(Exception):
    """Понятная студенту ошибка покупки (показываем через messages)."""


def course_price(course):
    price = getattr(course, 'price', None)
    if price is None or Decimal(price) <= 0:
        raise PurchaseError('У этого курса нет цены, купить его нельзя.')
    return Decimal(price)


def get_pending_order(student, course):
    return Order.objects.filter(student=student, course=course, status=OS.PENDING,
                                created_at__gte=timezone.now() - ORDER_TTL).first()


def _cancel_pending(order_pk):
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order_pk)
        if order.status != OS.PENDING:  # за это время успели оплатить — не трогаем
            return None
        payments = list(order.payments.select_for_update().filter(status=PS.PENDING))
        order.status = OS.CANCELLED
        order.save(update_fields=['status'])
        for p in payments:
            p.status = PS.CANCELLED
            p.save(update_fields=['status', 'updated_at'])
        release_promo(order)
    return payments


def _remote_cancel(payments):
    for p in payments:
        try:
            get_provider(p.provider).cancel(p)
        except Exception:
            log.warning('Remote cancel failed for payment %s', p.pk, exc_info=True)


def create_order(student, course, promo=None):

    price = course_price(course)
    if Enrollment.objects.filter(student=student, course=course,
                                 status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED]).exists():
        raise PurchaseError('Вы уже записаны на этот курс.')

    pending = get_pending_order(student, course)
    if pending:
        if pending.promo_code_id == (promo.pk if promo else None):
            return pending, False
        payments = _cancel_pending(pending.pk)
        if payments:
            _remote_cancel(payments)

    with transaction.atomic():
        locked = None
        discount, final = Decimal('0.00'), price
        if promo is not None:
            locked = PromoCode.objects.select_for_update().get(pk=promo.pk)  # блокировка строки промокода
            try:
                check_promo(locked, student, course)  # проверка ВНУТРИ блокировки
            except PromoError as exc:
                raise PurchaseError(str(exc))
            discount, final = calc_discount(locked, price)

        order = Order.objects.create(
            student=student, course=course, course_title=course.course_name,
            price_before_discount=price, discount_amount=discount, amount=final,
            currency=getattr(settings, 'PAYMENT_CURRENCY', 'UZS'),
            promo_code=locked, promo_code_text=locked.code if locked else '',
        )
        if locked is not None:
            try:
                with transaction.atomic():  # savepoint: IntegrityError не ломает внешнюю транзакцию
                    PromoCodeUsage.objects.create(promo_code=locked, user=student, order=order)
            except IntegrityError:
                raise PurchaseError('Вы уже использовали этот промокод.')
    return order, True


@transaction.atomic
def complete_free_order(order):
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.amount > 0:
        raise PurchaseError('Заказ требует оплаты.')
    if order.status == OS.PAID:
        return order
    now = timezone.now()
    Payment.objects.get_or_create(
        provider=Payment.Provider.FREE, external_id=f'free_{order.pk}',
        defaults={'order': order, 'amount': Decimal('0.00'), 'status': PS.PAID, 'paid_at': now},
    )
    order.status, order.paid_at = OS.PAID, now
    order.save(update_fields=['status', 'paid_at'])
    _enroll(order)
    return order


def start_payment(order, provider_code, request):
    try:
        provider = get_provider(provider_code)
    except ProviderUnavailable:
        raise PurchaseError('Этот способ оплаты недоступен.')

    with transaction.atomic():

        order.payments.filter(status=PS.PENDING).update(status=PS.CANCELLED)
        payment = Payment.objects.create(order=order, provider=provider.code, amount=order.amount)

    try:
        session = provider.create_checkout(payment, request)
    except Exception as exc:
        log.exception('create_checkout failed for payment %s', payment.pk)
        payment.status = PS.FAILED
        payment.note = str(exc)[:250]
        payment.save(update_fields=['status', 'note', 'updated_at'])
        raise PurchaseError('Не удалось создать платёж. Попробуйте позже.')

    payment.external_id = session.external_id
    payment.save(update_fields=['external_id', 'updated_at'])
    return payment, session.url


def _enroll(order):
    if not order.course_id:
        log.warning('Order %s paid but course was deleted', order.pk)
        return
    enrollment, created = Enrollment.objects.get_or_create(
        student=order.student, course=order.course,
        defaults={'status': Enrollment.Status.ACTIVE, 'source': Enrollment.Source.PURCHASE},
    )
    if not created and enrollment.status == Enrollment.Status.CANCELLED:
        enrollment.status = Enrollment.Status.ACTIVE
        enrollment.source = Enrollment.Source.PURCHASE
        enrollment.save(update_fields=['status', 'source'])


def _find_payment(provider_code, event):
    qs = Payment.objects.select_for_update().select_related('order')
    payment = None
    if event.external_id:
        payment = qs.filter(provider=provider_code, external_id=event.external_id).first()
    if payment is None and event.payment_id:
        payment = qs.filter(provider=provider_code, pk=event.payment_id).first()
    if payment is None and event.provider_ref:
        payment = qs.filter(provider=provider_code, provider_ref=event.provider_ref).first()
    return payment


@transaction.atomic
def apply_event(provider_code, event):

    payment = _find_payment(provider_code, event)
    if payment is None:
        log.warning('Webhook %s: payment not found (%s)', provider_code, event)
        return 'unknown'

    _, created = PaymentEvent.objects.get_or_create(
        provider=provider_code, event_id=event.event_id, defaults={'event_type': event.type})
    if not created:
        return 'duplicate'

    order = payment.order
    now = timezone.now()

    if event.type == 'paid':
        if payment.status in (PS.PAID, PS.REFUNDED):
            return 'already_paid'
        if event.amount is not None and event.amount < payment.amount:
            payment.status, payment.note = PS.FAILED, f'Сумма не совпала: пришло {event.amount}, ждали {payment.amount}'
            payment.save(update_fields=['status', 'note', 'updated_at'])
            log.error('Amount mismatch for payment %s', payment.pk)
            return 'amount_mismatch'
        payment.status, payment.paid_at = PS.PAID, now
        if event.provider_ref:
            payment.provider_ref = event.provider_ref
        payment.save(update_fields=['status', 'paid_at', 'provider_ref', 'updated_at'])
        # деньги получены → заказ оплачен, даже если он уже был автоотменён
        order.status, order.paid_at = OS.PAID, now
        order.save(update_fields=['status', 'paid_at'])
        _enroll(order)
        return 'paid'

    if event.type == 'failed':
        if payment.status == PS.PENDING:
            payment.status = PS.FAILED
            payment.save(update_fields=['status', 'updated_at'])
            if order.status == OS.PENDING:
                order.status = OS.FAILED
                order.save(update_fields=['status'])
                release_promo(order)
        return 'failed'

    if event.type == 'cancelled':
        if payment.status == PS.PENDING:
            payment.status = PS.CANCELLED
            payment.save(update_fields=['status', 'updated_at'])
        return 'cancelled'

    if event.type == 'refunded':
        payment.status = PS.REFUNDED
        payment.save(update_fields=['status', 'updated_at'])
        order.status = OS.REFUNDED
        order.save(update_fields=['status'])
        if order.course_id:
            Enrollment.objects.filter(student=order.student, course=order.course).update(
                status=Enrollment.Status.CANCELLED)
        return 'refunded'

    return 'ignored'


def cancel_expired_orders(now=None):
    cutoff = (now or timezone.now()) - ORDER_TTL
    ids = list(Order.objects.filter(status=OS.PENDING, created_at__lt=cutoff).values_list('pk', flat=True))
    cancelled = 0
    for pk in ids:
        payments = _cancel_pending(pk)
        if payments is None:
            continue
        _remote_cancel(payments)
        cancelled += 1
    return cancelled

# # onlinecourse/payment_services.py — вся бизнес-логика оплаты (views остаются тонкими)
# import logging
# from decimal import Decimal
#
# from django.conf import settings
# from django.db import transaction
# from django.utils import timezone
#
# from .models import Enrollment, Order, ORDER_TTL, Payment, PaymentEvent
# from .payment_providers import ProviderUnavailable, get_provider
#
# log = logging.getLogger(__name__)
# OS, PS = Order.Status, Payment.Status
#
#
# class PurchaseError(Exception):
#     """Понятная студенту ошибка покупки (показываем через messages)."""
#
#
# def course_price(course):
#     # ВАЖНО: нужно поле Course.price (DecimalField). Если у вас оно называется иначе — поменяйте здесь.
#     price = getattr(course, 'price', None)
#     if price is None or Decimal(price) <= 0:
#         raise PurchaseError('У этого курса нет цены, купить его нельзя.')
#     return Decimal(price)
#
#
# def create_order(student, course):
#     """Один курс за раз. Если уже есть свежий неоплаченный заказ — возвращаем его, не создаём второй."""
#     price = course_price(course)
#     if Enrollment.objects.filter(student=student, course=course,
#                                  status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED]).exists():
#         raise PurchaseError('Вы уже записаны на этот курс.')
#
#     fresh = timezone.now() - ORDER_TTL
#     order = Order.objects.filter(student=student, course=course, status=OS.PENDING,
#                                  created_at__gte=fresh).first()
#     if order:
#         return order, False
#     order = Order.objects.create(
#         student=student, course=course, course_title=course.course_name,
#         amount=price, currency=getattr(settings, 'PAYMENT_CURRENCY', 'UZS'),
#     )
#     return order, True
#
#
# def start_payment(order, provider_code, request):
#     """Создаёт попытку оплаты и возвращает (payment, ссылка на оплату)."""
#     try:
#         provider = get_provider(provider_code)
#     except ProviderUnavailable:
#         raise PurchaseError('Этот способ оплаты недоступен.')
#
#     with transaction.atomic():
#         # новая попытка → старые неоплаченные попытки этого заказа закрываем
#         order.payments.filter(status=PS.PENDING).update(status=PS.CANCELLED)
#         payment = Payment.objects.create(order=order, provider=provider.code, amount=order.amount)
#
#     try:  # обращение к провайдеру — ВНЕ транзакции (сетевой запрос не должен держать блокировку)
#         session = provider.create_checkout(payment, request)
#     except Exception as exc:
#         log.exception('create_checkout failed for payment %s', payment.pk)
#         payment.status = PS.FAILED
#         payment.note = str(exc)[:250]
#         payment.save(update_fields=['status', 'note', 'updated_at'])
#         raise PurchaseError('Не удалось создать платёж. Попробуйте позже.')
#
#     payment.external_id = session.external_id
#     payment.save(update_fields=['external_id', 'updated_at'])
#     return payment, session.url
#
#
# def _enroll(order):
#     """Автозапись на курс. get_or_create + unique_together: второй раз запись не создастся."""
#     if not order.course_id:
#         log.warning('Order %s paid but course was deleted', order.pk)
#         return
#     enrollment, created = Enrollment.objects.get_or_create(
#         student=order.student, course=order.course,
#         defaults={'status': Enrollment.Status.ACTIVE, 'source': Enrollment.Source.PURCHASE},
#     )
#     if not created and enrollment.status == Enrollment.Status.CANCELLED:
#         enrollment.status = Enrollment.Status.ACTIVE
#         enrollment.source = Enrollment.Source.PURCHASE
#         enrollment.save(update_fields=['status', 'source'])
#
#
# def _find_payment(provider_code, event):
#     qs = Payment.objects.select_for_update().select_related('order')
#     payment = None
#     if event.external_id:
#         payment = qs.filter(provider=provider_code, external_id=event.external_id).first()
#     if payment is None and event.payment_id:
#         payment = qs.filter(provider=provider_code, pk=event.payment_id).first()
#     if payment is None and event.provider_ref:
#         payment = qs.filter(provider=provider_code, provider_ref=event.provider_ref).first()
#     return payment
#
#
# @transaction.atomic
# def apply_event(provider_code, event):
#     """
#     Единственное место, где webhook меняет заказ. Идемпотентно в два слоя:
#       1) PaymentEvent с unique(provider, event_id): то же событие второй раз → 'duplicate';
#       2) проверка состояния: уже оплачено → ничего не делаем, enrollment не дублируется.
#     Любая ошибка откатывает ВСЁ (включая запись в PaymentEvent) → провайдер повторит доставку.
#     """
#     payment = _find_payment(provider_code, event)
#     if payment is None:
#         log.warning('Webhook %s: payment not found (%s)', provider_code, event)
#         return 'unknown'
#
#     _, created = PaymentEvent.objects.get_or_create(
#         provider=provider_code, event_id=event.event_id, defaults={'event_type': event.type})
#     if not created:
#         return 'duplicate'
#
#     order = payment.order
#     now = timezone.now()
#
#     if event.type == 'paid':
#         if payment.status in (PS.PAID, PS.REFUNDED):
#             return 'already_paid'
#         if event.amount is not None and event.amount < payment.amount:
#             payment.status, payment.note = PS.FAILED, f'Сумма не совпала: пришло {event.amount}, ждали {payment.amount}'
#             payment.save(update_fields=['status', 'note', 'updated_at'])
#             log.error('Amount mismatch for payment %s', payment.pk)
#             return 'amount_mismatch'
#         payment.status, payment.paid_at = PS.PAID, now
#         if event.provider_ref:
#             payment.provider_ref = event.provider_ref
#         payment.save(update_fields=['status', 'paid_at', 'provider_ref', 'updated_at'])
#         # деньги получены → заказ оплачен, даже если он уже был автоотменён
#         order.status, order.paid_at = OS.PAID, now
#         order.save(update_fields=['status', 'paid_at'])
#         _enroll(order)
#         return 'paid'
#
#     if event.type == 'failed':
#         if payment.status == PS.PENDING:
#             payment.status = PS.FAILED
#             payment.save(update_fields=['status', 'updated_at'])
#             if order.status == OS.PENDING:
#                 order.status = OS.FAILED
#                 order.save(update_fields=['status'])
#         return 'failed'
#
#     if event.type == 'cancelled':
#         if payment.status == PS.PENDING:
#             payment.status = PS.CANCELLED
#             payment.save(update_fields=['status', 'updated_at'])
#         return 'cancelled'
#
#     if event.type == 'refunded':
#         payment.status = PS.REFUNDED
#         payment.save(update_fields=['status', 'updated_at'])
#         order.status = OS.REFUNDED
#         order.save(update_fields=['status'])
#         if order.course_id:
#             Enrollment.objects.filter(student=order.student, course=order.course).update(
#                 status=Enrollment.Status.CANCELLED)
#         return 'refunded'
#
#     return 'ignored'
#
#
# def cancel_expired_orders(now=None):
#     """Отменяет неоплаченные заказы старше 30 минут. Вызывается из Celery Beat каждые 5 минут."""
#     cutoff = (now or timezone.now()) - ORDER_TTL
#     ids = list(Order.objects.filter(status=OS.PENDING, created_at__lt=cutoff).values_list('pk', flat=True))
#     cancelled = 0
#     for pk in ids:
#         with transaction.atomic():
#             order = Order.objects.select_for_update().get(pk=pk)
#             if order.status != OS.PENDING:  # за это время успели оплатить — не трогаем
#                 continue
#             payments = list(order.payments.select_for_update().filter(status=PS.PENDING))
#             order.status = OS.CANCELLED
#             order.save(update_fields=['status'])
#             for p in payments:
#                 p.status = PS.CANCELLED
#                 p.save(update_fields=['status', 'updated_at'])
#         for p in payments:  # закрыть сессию у провайдера (не критично, если не получилось)
#             try:
#                 get_provider(p.provider).cancel(p)
#             except Exception:
#                 log.warning('Remote cancel failed for payment %s', p.pk, exc_info=True)
#         cancelled += 1
#     return cancelled
