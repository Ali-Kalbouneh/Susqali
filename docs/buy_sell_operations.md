# Buy/sell controller

Trading remains stopped under D122. Both persistent HALT files must remain until
the owner reviews the completed capability and authorizes a bounded live test.
Changing `config/canary.toml` does not clear either HALT or authorize submissions.

The existing reference strategy now supports two explicit actions:

- BUY when the executable ask is sufficiently below reference fair value after
  costs and uncertainty, subject to the existing sizing and risk limits.
- SELL owned shares when the executable bid exceeds their reference hold value
  after costs and uncertainty. A falling reference value can justify an exit
  below entry cost. A gain over entry alone does not justify selling a position
  that remains underpriced relative to the reference markets.

YES sales use the YES bid. NO sales use one minus the YES ask. Valid exits take
priority over new entries in other markets. The controller keeps the one-share
order size, one outstanding order, 100 per-order cap, 1000 gross cap and 99000
entry cash floor. Sales reserve their fees and owned shares; they cannot short,
use margin or fund another order with unconfirmed proceeds. Missing or stale
market/account evidence and unresolved orders still stop submissions.

The venue may convert an unbacked SELL into a complementary BUY. Admission
therefore subtracts every retained sale reservation from actual owned shares.
Receipts must preserve the original action, side, price and quantity bounds.
Conversion or ambiguous execution leaves the command unresolved and blocks
replacement orders. Scoped order/fill recovery validates SELL fills at or above
their limit, including NO prices normalized to the YES basis internally.

Full account history reconstructs BUY debits, SELL credits, FIFO remaining cost
basis and realized gains/losses. Current cash and holdings must agree exactly
with that reconstruction and the durable order journal. Initial balance and a
conservative historical equity peak survive restarts and realized losses. Fees
remain conservatively held until independently proved; settlement, lending and
opposite-BUY netting are outside this cash-trade proof.

The API accepts whole-share order quantities. A fractional remaining position
below one share is retained and cannot be sold through this endpoint. A sale is
not guaranteed to fill: the book can change between decision and venue receipt.

The dashboard shows BUY/SELL actions alongside order status, fills, holdings,
cash holds and the kill switch. The Stop control stops both controllers and
persists their HALTs; it does not liquidate held shares.

## Completion evidence and remaining live verification

Offline tests exercise YES and NO exits, partial/full fills, limit violations,
converted receipts, share overcommitment, restart recovery, FIFO profit/loss,
and the real controller's BUY–SELL–BUY loop against an in-process fake venue.
Recorded decisions replay with explicit actions; original schema-1 BUY records
remain readable. The older settlement-only research simulator rejects sale
execution rather than treating a sale as a purchase.

Connected read-only checks can validate existing holdings, full history and
candidate startup without placing orders. They cannot prove that the venue will
accept an actual SELL. The remaining live acceptance step is an owner-authorized
one-share sale, followed by scoped fill recovery and exact portfolio/cash proof.
Do not describe simulated or read-only results as a completed live round trip.
