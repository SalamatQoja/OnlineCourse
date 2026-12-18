# onlinecourse/payment_providers.py — единый интерфейс провайдеров оплаты
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from django.conf import settings
from django.urls import reverse


class SignatureError(Exception):
    """Подпись webhook неверна — событие нельзя принимать."""


class ProviderUnavailable(Exception):
    """Провайдер не включён в настройках."""


@dataclass
class CheckoutSession:
    external_id: str
    url: str


@dataclass
class WebhookEvent:

    event_id: str
    type: str
    external_id: str = ''
    provider_ref: str = ''
    payment_id: Optional[int] = None
    amount: Optional[Decimal] = None


def _abs(request, name, args=None):
    path = reverse(name, args=args or [])
    site = getattr(settings, 'SITE_URL', '')
    return site.rstrip('/') + path if site else request.build_absolute_uri(path)


def _minor(amount):
    return int((Decimal(amount) * 100).quantize(Decimal('1')))


class BaseProvider:
    code = ''
    label = ''

    def create_checkout(self, payment, request) -> CheckoutSession:
        raise NotImplementedError

    def parse_webhook(self, request) -> WebhookEvent:
        raise NotImplementedError

    def cancel(self, payment):
        ""


class StubProvider(BaseProvider):

    code = 'stub'
    label = 'Тестовая оплата (без денег)'

    def create_checkout(self, payment, request):
        return CheckoutSession(
            external_id=f'stub_{secrets.token_hex(8)}',
            url=_abs(request, 'onlinecourse:payment_stub_checkout', [payment.pk]),
        )

    def parse_webhook(self, request):
        secret = (getattr(settings, 'PAYMENT_WEBHOOK_SECRET', '') or settings.SECRET_KEY).encode()
        expected = hmac.new(secret, request.body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(request.META.get('HTTP_X_STUB_SIGNATURE', ''), expected):
            raise SignatureError('bad signature')
        try:
            data = json.loads(request.body)
            return WebhookEvent(
                event_id=str(data['id']), type=data['type'],
                external_id=data.get('external_id', ''),
                amount=Decimal(str(data['amount'])) if data.get('amount') is not None else None,
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise SignatureError(f'bad payload: {exc}')


class StripeProvider(BaseProvider):
    code = 'stripe'
    label = 'Банковская карта (Stripe)'

    def _stripe(self):
        import stripe  # pip install stripe
        stripe.api_key = settings.STRIPE_SECRET_KEY
        return stripe

    def create_checkout(self, payment, request):
        stripe = self._stripe()
        order = payment.order
        session = stripe.checkout.Session.create(
            mode='payment',
            line_items=[{
                'quantity': 1,
                'price_data': {
                    'currency': order.currency.lower(),
                    'unit_amount': _minor(order.amount),
                    'product_data': {'name': order.course_title},
                },
            }],
            success_url=_abs(request, 'onlinecourse:payment_success', [order.pk]),
            cancel_url=_abs(request, 'onlinecourse:payment_cancel', [order.pk]),
            client_reference_id=str(order.pk),
            metadata={'payment_id': str(payment.pk), 'order_id': str(order.pk)},
            expires_at=int(time.time()) + 31 * 60,  # Stripe не принимает меньше 30 минут
        )
        return CheckoutSession(external_id=session.id, url=session.url)

    def cancel(self, payment):
        if payment.external_id:
            self._stripe().checkout.Session.expire(payment.external_id)

    def parse_webhook(self, request):
        stripe = self._stripe()
        try:
            event = stripe.Webhook.construct_event(
                request.body, request.META.get('HTTP_STRIPE_SIGNATURE', ''),
                settings.STRIPE_WEBHOOK_SECRET,
            )
        except Exception as exc:
            raise SignatureError(str(exc))

        etype = event['type']
        obj = event['data']['object']
        meta = obj.get('metadata') or {}
        payment_id = int(meta['payment_id']) if str(meta.get('payment_id', '')).isdigit() else None

        if etype in ('checkout.session.completed', 'checkout.session.async_payment_succeeded'):
            # completed приходит и для способов с отложенной оплатой — тогда payment_status != 'paid'
            kind = 'paid' if obj.get('payment_status') == 'paid' else 'ignore'
        elif etype == 'checkout.session.async_payment_failed':
            kind = 'failed'
        elif etype == 'checkout.session.expired':
            kind = 'cancelled'
        elif etype == 'charge.refunded':
            kind = 'refunded' if obj.get('refunded') else 'ignore'  # частичный возврат не обрабатываем
        else:
            kind = 'ignore'

        if etype == 'charge.refunded':
            return WebhookEvent(event_id=event['id'], type=kind, provider_ref=obj.get('payment_intent') or '')
        total = obj.get('amount_total')
        return WebhookEvent(
            event_id=event['id'], type=kind, external_id=obj.get('id', ''),
            provider_ref=obj.get('payment_intent') or '', payment_id=payment_id,
            amount=(Decimal(total) / 100) if total is not None else None,
        )


PROVIDERS = {cls.code: cls for cls in (StubProvider, StripeProvider)}


def enabled_codes():
    codes = list(getattr(settings, 'PAYMENT_PROVIDERS_ENABLED', ['stub']))
    # Заглушка = «оплатить бесплатно»: в боевом режиме её быть не должно
    if not getattr(settings, 'PAYMENT_STUB_ENABLED', settings.DEBUG):
        codes = [c for c in codes if c != 'stub']
    return [c for c in codes if c in PROVIDERS]


def get_provider(code):
    if code not in enabled_codes():
        raise ProviderUnavailable(code)
    return PROVIDERS[code]()


def provider_choices():
    return [(c, PROVIDERS[c].label) for c in enabled_codes()]
