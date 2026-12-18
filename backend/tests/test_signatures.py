import hashlib
import hmac
import time
from app.payments.signatures import verify_cryptopay_signature, verify_xrocket_signature


def test_cryptopay_signature():
    body = b'{"update_type":"invoice_paid"}'
    token = "test-token"
    secret = hashlib.sha256(token.encode()).digest()
    signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
    assert verify_cryptopay_signature(body, signature=signature, api_token=token)
    assert not verify_cryptopay_signature(body, signature="bad", api_token=token)


def test_xrocket_signature():
    body = b'{"type":"invoice"}'
    timestamp = str(int(time.time() * 1000))
    secret = "webhook-secret"
    signature = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert verify_xrocket_signature(body, signature=signature, version="v1", timestamp_ms=timestamp, secret=secret)
