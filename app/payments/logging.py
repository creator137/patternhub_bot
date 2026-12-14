"""Keep the webhook capability token out of application access logs."""
import logging
import re


class RedactWebhookToken(logging.Filter):
    def filter(self, record):
        text = record.getMessage()
        redacted = re.sub(r'(/api/payments/webhook/)[^\s?"\\]+', r'\1[redacted]', text)
        if redacted != text:
            record.msg = redacted
            record.args = ()
        return True


def protect_webhook_logs():
    logger = logging.getLogger('uvicorn.access')
    if not any(isinstance(f, RedactWebhookToken) for f in logger.filters):
        logger.addFilter(RedactWebhookToken())
