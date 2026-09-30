# Susquehanna read-only API fixtures

Synthetic, sanitized values shaped from the official OpenAPI schemas reviewed
2026-09-29. No live response, participant profile, account balance, credential,
or private information is included. Numeric API fields are JSON numbers; the
adapter decodes them directly to `Decimal` and does not authorize trading.
