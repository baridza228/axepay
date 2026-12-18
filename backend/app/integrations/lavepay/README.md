# LavePay Merchant API adapter

The adapter uses the documented Merchant API base URL `https://api.laveshka.io/merchant/v1`
and the `X-Api-Key: LAVE-...` header. It includes typed calls for merchant status,
service rates, QR payments, card/SBP payouts, Steam, mobile top-ups and Telegram
Stars/Premium orders.

Set `LAVEPAY_API_KEY` only in the server `.env`/secret manager. Never commit it or
paste it into chat. Confirm in Laveshka that the merchant is active and that
`payouts_enabled` is true. Some directions require merchant verification and
separate provider-side enablement.

Important implementation boundary: this client is only the external API adapter.
The application must reserve the user's internal USDT ledger balance before
calling a spending endpoint, reuse the same `idempotency_key` after timeouts,
reconcile the provider's `debit` and `status`, and only then finalize or release
the reservation. Do not directly expose these methods to clients or enable live
orders until that orchestration and signed webhook/status reconciliation exist.
