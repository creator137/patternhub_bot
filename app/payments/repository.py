from datetime import datetime, timezone
import json
from uuid import uuid4

from app.database import Database
from app.payments.yookassa import PaymentError


class PaymentRepository:
    def __init__(self, database: Database):
        self.database = database

    def get(self, order_id):
        with self.database.connect() as db:
            row = db.execute('SELECT * FROM payment_orders WHERE id=?', (order_id,)).fetchone()
        return dict(row) if row else None

    def by_payment(self, payment_id):
        with self.database.connect() as db:
            row = db.execute('SELECT * FROM payment_orders WHERE payment_id=?', (payment_id,)).fetchone()
        return dict(row) if row else None

    def prepare(self, user_id, request_key, offer, return_url, shop_id):
        with self.database.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT p.* FROM payment_requests r JOIN payment_orders p ON p.id=r.order_id
                WHERE r.user_id=? AND r.request_key=?''', (user_id,request_key)).fetchone()
            if not row:
                row = db.execute('SELECT * FROM payment_orders WHERE user_id=? AND request_key=?',
                                 (user_id, request_key)).fetchone()
            if not row:
                # Double taps with new request IDs share the same outstanding payment.
                row = db.execute("SELECT * FROM payment_orders WHERE user_id=? AND status IN ('creating','pending','waiting_for_capture') ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
            if row:
                if row['shop_id'] != shop_id or bool(row['test_mode']) != offer['test_mode']:
                    raise PaymentError('Незавершённый платёж относится к другим настройкам магазина.')
                if row['status'] == 'creating' and not row['payment_id']:
                    age = datetime.now(timezone.utc) - datetime.fromisoformat(row['created_at']).replace(tzinfo=timezone.utc)
                    if age.total_seconds() >= 23 * 3600:
                        # Provider remembers Idempotence-Key for 24h only. Never blindly recreate.
                        raise PaymentError('Статус старого платежа требует проверки администратором.')
                db.execute('INSERT OR IGNORE INTO payment_requests(user_id,request_key,order_id) VALUES(?,?,?)',
                           (user_id,request_key,row['id']))
                return dict(row)
            order_id = str(uuid4())
            payload = {'amount': {'value': offer['amount'], 'currency': 'RUB'}, 'capture': True,
                       'description': offer['description'],
                       'confirmation': {'type': 'redirect', 'return_url': return_url},
                       'metadata': {'order_id': order_id}}
            db.execute('''INSERT INTO payment_orders
                (id,user_id,request_key,shop_id,amount,currency,description,test_mode,payload)
                VALUES(?,?,?,?,?,?,?,?,?)''',
                (order_id,user_id,request_key,shop_id,offer['amount'],'RUB',offer['description'],int(offer['test_mode']),json.dumps(payload)))
            db.execute('INSERT INTO payment_requests(user_id,request_key,order_id) VALUES(?,?,?)',
                       (user_id,request_key,order_id))
            return dict(db.execute('SELECT * FROM payment_orders WHERE id=?',(order_id,)).fetchone())

    def apply(self, order_id, payment):
        with self.database.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM payment_orders WHERE id=?',(order_id,)).fetchone()
            # Never regress a terminal status because an older response arrived late.
            terminal = row['status'] in ('succeeded','canceled')
            status = row['status'] if terminal else payment['status']
            url = (payment.get('confirmation') or {}).get('confirmation_url')
            db.execute('''UPDATE payment_orders SET payment_id=?,status=?,
                confirmation_url=COALESCE(?,confirmation_url),updated_at=CURRENT_TIMESTAMP,
                paid_at=CASE WHEN ?='succeeded' THEN COALESCE(paid_at,CURRENT_TIMESTAMP) ELSE paid_at END
                WHERE id=?''', (payment['id'],status,url,status,order_id))
        return self.get(order_id)
