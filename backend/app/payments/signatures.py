import hashlib
import hmac
import time


def verify_xrocket_signature(raw_body: bytes, *, signature: str, version: str,
                             timestamp_ms: str, secret: str,
                             tolerance_seconds: int = 300) -> bool:
    if version != "v1" or not signature or not timestamp_ms or not secret:
        return False
    try:
        timestamp = int(timestamp_ms)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time() * 1000) - timestamp) > tolerance_seconds * 1000:
        return False
    signed = timestamp_ms.encode() + b"." + raw_body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_cryptopay_signature(raw_body: bytes, *, signature: str, api_token: str) -> bool:
    if not signature or not api_token:
        return False
    secret = hashlib.sha256(api_token.encode()).digest()
    expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_lavepay_signature(raw_body: bytes, *, signature: str, timestamp: str,
                             secret: str, tolerance_seconds: int = 300) -> bool:
    """Verify LavePay v1 HMAC over timestamp and raw request body."""
    if not signature or not timestamp or not secret:
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    # Accept seconds or milliseconds, normalize to seconds.
    if ts > 10_000_000_000:
        ts //= 1000
    if abs(int(time.time()) - ts) > tolerance_seconds:
        return False
    signed = timestamp.encode() + b"." + raw_body
    expected = "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
