from uuid import UUID
import hmac

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.payments.repository import PaymentRepository
from app.payments.service import PaymentService
from app.payments.yookassa import PaymentError, YooKassaSettings
from app.web.auth import require_user


class CreatePayment(BaseModel):
    model_config = {'extra':'forbid'}
    request_id: UUID


class NotificationObject(BaseModel):
    id: UUID


class Notification(BaseModel):
    type: str
    event: str
    object: NotificationObject


def payment_router(database, settings=None):
    from app.payments.logging import protect_webhook_logs
    protect_webhook_logs()
    router = APIRouter(prefix='/api/payments', tags=['payments'])
    service = PaymentService(PaymentRepository(database), settings or YooKassaSettings.from_env())

    @router.get('/offer')
    def offer():
        try:
            return service.settings.offer()
        except PaymentError:
            # Misconfigured payments must never break public catalog browsing.
            return {'enabled':False}

    @router.post('')
    async def create(value: CreatePayment, user_id: int = Depends(require_user)):
        try:
            return await service.create(user_id, str(value.request_id))
        except PaymentError as error:
            raise HTTPException(503,str(error)) from None

    @router.post('/webhook/{token}')
    async def webhook(token: str, value: Notification):
        expected = service.settings.webhook_token
        if len(expected) < 32 or not hmac.compare_digest(token,expected):
            raise HTTPException(403,'Webhook authorization required')
        if value.type != 'notification' or value.event not in {'payment.succeeded','payment.canceled','payment.waiting_for_capture'}:
            return {'ok':True}
        if not service.settings.shop_id or not service.settings.secret_key:
            raise HTTPException(503,'Payments are not configured')
        try:
            await service.notification(str(value.object.id))
        except PaymentError:
            # Non-200 asks the provider to redeliver; no client-supplied status accepted.
            raise HTTPException(503,'Payment verification temporarily unavailable') from None
        return {'ok':True}

    @router.get('/{order_id}')
    async def status(order_id: UUID, user_id: int = Depends(require_user)):
        try:
            return await service.refresh(str(order_id),user_id)
        except LookupError:
            raise HTTPException(404,'Payment not found') from None
        except PaymentError as error:
            raise HTTPException(503,str(error)) from None

    return router, service
