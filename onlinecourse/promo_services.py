from decimal import Decimal, ROUND_HALF_UP

from django.core.cache import cache
from django.utils import timezone

from .models import PromoCode, PromoCodeUsage

CENT = Decimal('0.01')
MAX_FAILED_ATTEMPTS = 10
ATTEMPT_WINDOW = 10 * 60


class PromoError(Exception):
    """Понятная пользователю причина отказа."""


STATE_LABELS = {
    'active': 'Активен', 'inactive': 'Выключен', 'expired': 'Срок истёк', 'exhausted': 'Лимит исчерпан',
}


def normalize_code(code):
    return (code or '').strip().upper()


def find_promo(code):
    code = normalize_code(code)
    return PromoCode.objects.filter(code__iexact=code).first() if code else None


def promo_state(promo, used=None, now=None):
    now = now or timezone.now()
    if not promo.is_active:
        return 'inactive'
    if now > promo.valid_to:
        return 'expired'
    if promo.limit:
        count = promo.usages.count() if used is None else used
        if count >= promo.limit:
            return 'exhausted'
    return 'active'


def check_promo(promo, user, course, ignore_order=None):
    usages = promo.usages.all()
    if ignore_order is not None:
        usages = usages.exclude(order=ignore_order)

    state = promo_state(promo, used=usages.count())
    if state == 'inactive':
        raise PromoError('Промокод недействителен.')
    if state == 'expired':
        raise PromoError('Срок действия промокода истёк.')
    if state == 'exhausted':
        raise PromoError('Лимит использований промокода исчерпан.')
    if promo.course_id and promo.course_id != course.pk:
        raise PromoError('Этот промокод не подходит для выбранного курса.')
    if usages.filter(user=user).exists():
        raise PromoError('Вы уже использовали этот промокод.')


def calc_discount(promo, price):
    price = Decimal(price)
    if promo.discount_type == PromoCode.DiscountType.PERCENT:
        discount = (price * promo.discount_value / Decimal('100')).quantize(CENT, rounding=ROUND_HALF_UP)
    else:
        discount = Decimal(promo.discount_value)
    discount = min(max(discount, Decimal('0')), price)
    return discount, price - discount


def release_promo(order):
    PromoCodeUsage.objects.filter(order=order).delete()


def _key(user):
    return f'promo_failed_{user.pk}'


def too_many_attempts(user):
    return cache.get(_key(user), 0) >= MAX_FAILED_ATTEMPTS


def register_failed_attempt(user):
    key = _key(user)
    if cache.add(key, 1, ATTEMPT_WINDOW) is False:
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, ATTEMPT_WINDOW)
