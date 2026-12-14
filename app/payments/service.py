import asyncio
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from uuid import UUID

from app.payments.repository import PaymentRepository
from app.payments.yookassa import PaymentError, YooKassaClient, YooKassaSettings


class PaymentService:
    def __init__(self, repository: PaymentRepository, settings: YooKassaSettings, client=None):
        self.repository = repository
        self.settings = settings
        self.client = client or YooKassaClient(settings)

    @staticmethod
    def public(order):
        return {key: order[key] for key in ('id','status','amount','currency','description',
                                           'confirmation_url','created_at','paid_at')} | {'test_mode':bool(order['test_mode'])}

    async def create(self, user_id, request_key):
        offer = self.settings.offer()
        if not offer['enabled']:
            raise PaymentError('Приём платежей пока выключен.')
        order = await asyncio.to_thread(self.repository.prepare, user_id, request_key, offer, self.settings.return_url, self.settings.shop_id)
        if not order['payment_id']:
            payment = await self.client.create(json.loads(order['payload']), order['id'])
            self.validate(order, payment)
            order = await asyncio.to_thread(self.repository.apply, order['id'], payment)
        return self.public(order)

    def validate(self, order, payment):
        try:
            if order['shop_id'] != self.settings.shop_id:
                raise ValueError()
            UUID(payment['id'])
            if order['payment_id'] and payment['id'] != order['payment_id']:
                raise ValueError()
            if (payment['status'] not in {'pending','waiting_for_capture','succeeded','canceled'}
                    or payment['amount']['currency'] != order['currency']
                    or Decimal(payment['amount']['value']) != Decimal(order['amount'])
                    or type(payment['test']) is not bool or payment['test'] != bool(order['test_mode'])
                    or payment.get('metadata',{}).get('order_id') != order['id']
                    or (payment['status']=='succeeded' and payment.get('paid') is not True)):
                raise ValueError()
            url = (payment.get('confirmation') or {}).get('confirmation_url')
            if url:
                parsed = urlsplit(url)
                host = parsed.hostname or ''
                if (parsed.scheme!='https' or parsed.username or parsed.password
                    or not any(host==domain or host.endswith('.'+domain) for domain in ('yoomoney.ru','yookassa.ru'))):
                    raise ValueError()
            if payment['status']=='pending' and not url and not order.get('confirmation_url'):
                raise ValueError()
        except (ValueError, InvalidOperation, KeyError, TypeError, AttributeError):
            raise PaymentError('Не удалось подтвердить данные платежа.') from None

    async def refresh(self, order_id, user_id=None):
        order = await asyncio.to_thread(self.repository.get, order_id)
        if not order or (user_id is not None and order['user_id']!=user_id):
            raise LookupError('Payment not found')
        if order['payment_id'] and order['status'] not in {'succeeded','canceled'}:
            payment = await self.client.get(order['payment_id'])
            self.validate(order, payment)
            order = await asyncio.to_thread(self.repository.apply, order_id, payment)
        return self.public(order)

    async def notification(self, payment_id):
        # A webhook is only a wake-up signal, never authoritative payment data.
        order = await asyncio.to_thread(self.repository.by_payment, payment_id)
        if order:
            await self.refresh(order['id'])
        else:
            # Notification can arrive before the create-payment response.
            payment = await self.client.get(payment_id)
            order_id = (payment.get('metadata') or {}).get('order_id')
            if not isinstance(order_id,str):
                return
            order = await asyncio.to_thread(self.repository.get, order_id)
            if order:
                self.validate(order, payment)
                await asyncio.to_thread(self.repository.apply, order['id'], payment)
