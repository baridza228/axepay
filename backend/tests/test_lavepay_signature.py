import hashlib
import hmac
import time
from app.payments.signatures import verify_lavepay_signature


def test_lavepay_signature_v1():
    body = b'{"id":"evt_test","type":"invoice.paid"}'
    timestamp = str(int(time.time()))
    secret = "whsec_test_secret"
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert verify_lavepay_signature(body, signature="v1=" + digest,
                                    timestamp=timestamp, secret=secret)


def test_lavepay_rejects_bad_signature():
    assert not verify_lavepay_signature(b"{}", signature="v1=bad",
                                        timestamp=str(int(time.time())), secret="secret")
