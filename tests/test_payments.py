import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from app.database import Database
from app.payments.repository import PaymentRepository
from app.payments.service import PaymentService
from app.payments.yookassa import YooKassaSettings, YooKassaClient, PaymentError
from app.web.auth import WebSettings
from app.web.main import create_app
from test_web import signed

SETTINGS=YooKassaSettings('123','test_private_key','https://example.com/return','99.00',
                         'Тестовый платёж',True,True,'test-webhook-token-at-least-32-characters')


class PaymentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=Database(Path(self.tmp.name)/'catalog.sqlite3');self.db.initialize()
        self.repo=PaymentRepository(self.db)
        self.client=AsyncMock()
        self.service=PaymentService(self.repo,SETTINGS,self.client)
        self.provider_id=str(uuid4())
        def create(payload,key):
            return {'id':self.provider_id,'status':'pending','amount':payload['amount'],
                    'test':True,'paid':False,'metadata':payload['metadata'],
                    'confirmation':{'confirmation_url':'https://yoomoney.ru/checkout/test'}}
        self.client.create.side_effect=create

    async def create(self,user=42,key=None):
        return await self.service.create(user,key or str(uuid4()))

    def succeeded(self,order):
        return dict(id=self.provider_id,status='succeeded',amount={'value':'99.00','currency':'RUB'},
                    test=True,paid=True,metadata={'order_id':order['id']})

    async def test_double_click_and_repeat_request_reuse_payment(self):
        key=str(uuid4());one=await self.create(key=key)
        for two in (await self.create(key=key),await self.create()):
            self.assertEqual(one['id'],two['id'])
        self.assertEqual(self.client.create.await_count,1)
        self.assertEqual(one['amount'],'99.00')
        self.assertNotIn('payload',one);self.assertNotIn('user_id',one)
        self.db.initialize();self.assertEqual((await self.create())['id'],one['id'])

    async def test_double_click_alias_still_returns_same_order_after_completion(self):
        original=await self.create();alias=str(uuid4())
        self.assertEqual((await self.create(key=alias))['id'],original['id'])
        self.client.get.return_value=self.succeeded(original)
        await self.service.refresh(original['id'],42)
        self.assertEqual((await self.create(key=alias))['id'],original['id'])
        self.assertEqual(self.client.create.await_count,1)

    async def test_concurrent_creates_use_same_provider_idempotence_key(self):
        results=await asyncio.gather(self.create(),self.create())
        self.assertEqual(results[0]['id'],results[1]['id'])
        self.assertEqual({call.args[1] for call in self.client.create.call_args_list},{results[0]['id']})
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM payment_orders').fetchone()[0],1)

    async def test_network_uncertainty_retries_identical_persisted_payload(self):
        self.client.create.side_effect=PaymentError('Network')
        key=str(uuid4())
        with self.assertRaises(PaymentError):await self.create(key=key)
        first=self.client.create.call_args
        self.service.settings=replace(SETTINGS,amount='199.00',description='Changed')
        with self.assertRaises(PaymentError):await self.create(key=key)
        self.assertEqual(first,self.client.create.call_args)

    async def test_old_uncertain_payment_never_recreated_after_provider_idempotency_window(self):
        self.client.create.side_effect=PaymentError('Network')
        with self.assertRaises(PaymentError):await self.create()
        with self.db.connect() as db:db.execute("UPDATE payment_orders SET created_at=datetime('now','-24 hours')")
        with self.assertRaisesRegex(PaymentError,'администратором'):await self.create()
        self.assertEqual(self.client.create.await_count,1)

    async def test_status_and_duplicate_webhooks_verified_not_trusted(self):
        order=await self.create();self.client.get.return_value=self.succeeded(order)
        await self.service.notification(self.provider_id)
        paid=await self.service.refresh(order['id'],42)
        self.assertEqual(paid['status'],'succeeded');self.assertIsNotNone(paid['paid_at'])
        await self.service.notification(self.provider_id)
        self.assertEqual((await self.service.refresh(order['id'],42))['paid_at'],paid['paid_at'])
        with self.assertRaises(LookupError):await self.service.refresh(order['id'],99)
        self.assertEqual(self.client.get.await_count,1)

    async def test_tampered_amount_currency_metadata_test_and_paid_rejected(self):
        order=await self.create()
        for changes in ({'amount':{'value':'1.00','currency':'RUB'}},
                        {'amount':{'value':'99.00','currency':'USD'}},
                        {'metadata':{'order_id':'other'}},{'test':False},{'paid':False},{'id':str(uuid4())}):
            self.client.get.return_value=self.succeeded(order)|changes
            with self.assertRaises(PaymentError):await self.service.refresh(order['id'],42)
        self.assertEqual(self.repo.get(order['id'])['status'],'pending')

    async def test_webhook_before_create_response_can_bind_order(self):
        order=self.repo.prepare(42,str(uuid4()),SETTINGS.offer(),SETTINGS.return_url,SETTINGS.shop_id)
        self.client.get.return_value=self.succeeded(order)
        await self.service.notification(self.provider_id)
        self.assertEqual(self.repo.get(order['id'])['status'],'succeeded')

    async def test_config_validation_disabled_and_no_secret_repr(self):
        self.assertEqual(YooKassaSettings().offer(),{'enabled':False})
        self.assertNotIn('private_key',repr(SETTINGS))
        for changes in ({'amount':'NaN'},{'amount':'0'},{'amount':'1.001'},{'return_url':'http://example.com'},
                        {'secret_key':'live_key'},{'description':''}):
            with self.assertRaises(PaymentError):replace(SETTINGS,**changes).offer()
        self.service.settings=YooKassaSettings()
        with self.assertRaises(PaymentError):await self.create()

    async def test_shop_switch_and_terminal_regression_blocked(self):
        order=await self.create()
        self.service.settings=replace(SETTINGS,shop_id='999')
        with self.assertRaises(PaymentError):await self.create()
        self.service.settings=SETTINGS
        self.repo.apply(order['id'],self.succeeded(order))
        self.repo.apply(order['id'],self.succeeded(order)|{'status':'pending'})
        self.assertEqual(self.repo.get(order['id'])['status'],'succeeded')

    async def test_client_uses_basic_auth_and_same_idempotence_key_for_retry(self):
        calls=[]
        def handler(request):
            calls.append(request)
            if len(calls)==1:return httpx.Response(503)
            return httpx.Response(200,json={'id':self.provider_id})
        client=YooKassaClient(SETTINGS,httpx.MockTransport(handler))
        with patch('app.payments.yookassa.asyncio.sleep',new=AsyncMock()):
            await client.create({'test':'payload'},'stable-key')
        self.assertEqual(len(calls),2)
        self.assertTrue(calls[0].headers['Authorization'].startswith('Basic '))
        self.assertEqual(calls[0].headers['Idempotence-Key'],'stable-key')
        self.assertEqual(calls[0].content,calls[1].content)

    async def test_invalid_confirmation_url_rejected(self):
        self.client.create.side_effect=lambda payload,key:dict(id=self.provider_id,status='pending',test=True,
            amount=payload['amount'],metadata=payload['metadata'],confirmation={'confirmation_url':'https://evil.example/pay'})
        with self.assertRaises(PaymentError):await self.create()


class PaymentApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=Database(Path(self.tmp.name)/'catalog.sqlite3')
        self.app=create_app(self.db,WebSettings('test-token'),payment_settings=SETTINGS)
        self.client=TestClient(self.app);self.addCleanup(self.client.close)
        self.auth={'X-Telegram-Init-Data':signed()}

    def test_auth_price_injection_and_unknown_order(self):
        url='/api/payments';body={'request_id':str(uuid4())}
        self.assertEqual(self.client.post(url,json=body).status_code,401)
        self.assertEqual(self.client.post(url,json=body|{'amount':'1'},headers=self.auth).status_code,422)
        self.assertEqual(self.client.get(url+'/'+str(uuid4()),headers=self.auth).status_code,404)
        offer=self.client.get(url+'/offer').json()
        self.assertEqual(offer['amount'],'99.00');self.assertNotIn('secret_key',offer)

    def test_webhook_requires_token_and_rechecks_upstream(self):
        body={'type':'notification','event':'payment.succeeded','object':{'id':str(uuid4()),'status':'succeeded'}}
        service=self.app.state.payments
        service.notification=AsyncMock()
        self.assertEqual(self.client.post('/api/payments/webhook/invalid',json=body).status_code,403)
        service.notification.assert_not_awaited()
        self.assertEqual(self.client.post('/api/payments/webhook/'+SETTINGS.webhook_token,json=body).status_code,200)
        service.notification.assert_awaited_once_with(body['object']['id'])
        service.notification.side_effect=PaymentError('upstream')
        self.assertEqual(self.client.post('/api/payments/webhook/'+SETTINGS.webhook_token,json=body).status_code,503)

    def test_api_create_poll_and_owner_boundary_end_to_end(self):
        service=self.app.state.payments
        payment_id=str(uuid4())
        def pending(payload,key):
            return {'id':payment_id,'status':'pending','amount':payload['amount'],'test':True,
                    'metadata':payload['metadata'],'confirmation':{'confirmation_url':'https://yoomoney.ru/pay/test'}}
        service.client=AsyncMock();service.client.create.side_effect=pending
        body={'request_id':str(uuid4())}
        response=self.client.post('/api/payments',headers=self.auth,json=body)
        self.assertEqual(response.status_code,200);order=response.json()
        second=self.client.post('/api/payments',headers=self.auth,json=body).json()
        self.assertEqual(second['id'],order['id']);self.assertEqual(service.client.create.await_count,1)
        url='/api/payments/'+order['id']
        self.assertEqual(self.client.get(url,headers={'X-Telegram-Init-Data':signed(99)}).status_code,404)
        service.client.get.return_value=dict(id=payment_id,status='succeeded',amount={'value':'99.00','currency':'RUB'},
            test=True,paid=True,metadata={'order_id':order['id']})
        response=self.client.get(url,headers=self.auth)
        self.assertEqual(response.json()['status'],'succeeded')
        with self.db.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM payment_orders').fetchone()[0],1)

    def test_unconfigured_offer_does_not_break_catalog(self):
        self.app.state.payments.settings=replace(SETTINGS,amount='invalid')
        self.assertEqual(self.client.get('/api/payments/offer').json(),{'enabled':False})
        self.assertEqual(self.client.get('/api/meta').status_code,200)

    def test_webhook_token_redacted_from_access_log(self):
        import logging
        from app.payments.logging import RedactWebhookToken
        record=logging.LogRecord('uvicorn.access',20,'',0,'%s - "%s %s HTTP/%s" %s',
            ('127.0.0.1','POST','/api/payments/webhook/'+SETTINGS.webhook_token,'1.1',200),None)
        RedactWebhookToken().filter(record)
        self.assertNotIn(SETTINGS.webhook_token,record.getMessage())
        self.assertIn('[redacted]',record.getMessage())
