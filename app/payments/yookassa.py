from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import asyncio
import os
from urllib.parse import urlsplit

import httpx


class PaymentError(Exception):
    """Public-safe error: never include upstream bodies or credentials."""


@dataclass(frozen=True)
class YooKassaSettings:
    shop_id: str = ''
    secret_key: str = field(default='', repr=False)
    return_url: str = ''
    amount: str = ''
    description: str = ''
    enabled: bool = False
    test_mode: bool = True
    webhook_token: str = field(default='', repr=False)

    @classmethod
    def from_env(cls):
        return cls(os.getenv('YOOKASSA_SHOP_ID', '').strip(),
                   os.getenv('YOOKASSA_SECRET_KEY', '').strip(),
                   os.getenv('YOOKASSA_RETURN_URL', '').strip(),
                   os.getenv('YOOKASSA_AMOUNT', '').strip(),
                   os.getenv('YOOKASSA_DESCRIPTION', '').strip(),
                   os.getenv('YOOKASSA_ENABLED', 'false').lower() == 'true',
                   os.getenv('YOOKASSA_TEST_MODE', 'true').lower() == 'true',
                   os.getenv('YOOKASSA_WEBHOOK_TOKEN', '').strip())

    def offer(self):
        if not self.enabled:
            return {'enabled': False}
        try:
            amount = Decimal(self.amount)
            url = urlsplit(self.return_url)
            if (not self.shop_id or not self.secret_key or not self.description
                    or len(self.description) > 128 or not amount.is_finite()
                    or not Decimal('1') <= amount <= Decimal('1000000')
                    or amount != amount.quantize(Decimal('.01'))
                    or url.scheme != 'https' or not url.hostname or url.username or url.password):
                raise ValueError()
            if self.test_mode != self.secret_key.startswith('test_'):
                raise ValueError()
        except (ValueError, InvalidOperation):
            raise PaymentError('Оплата не настроена. Обратитесь к администратору.') from None
        return {'enabled': True, 'amount': format(amount, '.2f'), 'currency': 'RUB',
                'description': self.description, 'test_mode': self.test_mode}


class YooKassaClient:
    def __init__(self, settings: YooKassaSettings, transport=None):
        self.settings = settings
        self.transport = transport

    async def request(self, method, path, *, payload=None, key=None):
        headers = {'Idempotence-Key': key} if key else {}
        async with httpx.AsyncClient(base_url='https://api.yookassa.ru/v3/',
                auth=(self.settings.shop_id, self.settings.secret_key),
                timeout=httpx.Timeout(35, connect=10), follow_redirects=False,
                trust_env=False, transport=self.transport) as client:
            for attempt in range(3):
                try:
                    response = await client.request(method, path, json=payload, headers=headers)
                    if response.status_code == 429 or response.status_code >= 500:
                        if attempt < 2:
                            await asyncio.sleep(.5 * (attempt + 1))
                            continue
                    if not response.is_success:
                        raise PaymentError('Платёжный сервис отклонил запрос. Обратитесь к администратору.')
                    data = response.json()
                    if not isinstance(data, dict):
                        raise ValueError()
                    return data
                except httpx.TransportError:
                    if attempt < 2:
                        await asyncio.sleep(.5 * (attempt + 1))
                        continue
                except (ValueError, TypeError):
                    pass
                raise PaymentError('Не удалось получить статус оплаты. Повторите запрос позже.') from None
        raise PaymentError('Платёжный сервис временно недоступен.')

    async def create(self, payload, key):
        return await self.request('POST', 'payments', payload=payload, key=key)

    async def get(self, payment_id):
        return await self.request('GET', 'payments/' + payment_id)
