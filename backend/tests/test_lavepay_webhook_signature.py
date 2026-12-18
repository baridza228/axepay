import hashlib, hmac
from app.payments.signatures import verify_lavepay_signature


def test_lavepay_signature_matches_raw_body(monkeypatch):
    secret = "whsec_test"
    timestamp = "1787479200"
    body = b'{"id":"evt_1","type":"steam_order.completed"}'
    expected = "v1=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    import app.payments.signatures as signatures
    monkeypatch.setattr(signatures.time, "time", lambda: 1787479200)
    assert verify_lavepay_signature(body, signature=expected, timestamp=timestamp, secret=secret)
