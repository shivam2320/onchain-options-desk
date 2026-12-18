"""Immediate-cross paper execution, bounded by observed top-of-book liquidity.

No queue model, resting orders, atomic spreads, or implied fills from mark prices.
All effects from one observation commit together, preventing duplicate replay.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN

from .models import ZERO, Snapshot, find_quote, number, timestamp


class Engine:
    def __init__(self, store, strategy, max_open_cost="500", max_quote_age=30):
        self.store = store
        self.strategy = strategy
        self.max_open_cost = number(max_open_cost)
        self.max_quote_age = max_quote_age
        if self.max_open_cost <= ZERO or max_quote_age <= 0:
            raise ValueError("Risk limits must be positive")

    def run(self, raw, replay=False, now=None):
        snapshot = Snapshot.parse(raw)
        clock = snapshot.observed_at if replay else (now or datetime.now(timezone.utc))
        age = (clock - snapshot.observed_at).total_seconds()
        if age < -5 or age > self.max_quote_age:
            raise ValueError("Snapshot is stale or from the future; use --replay for historical data")
        mode = ("replay:" if replay else "paper:") + snapshot.source
        encoded = json.dumps(raw, sort_keys=True, separators=(",", ":"))
        observation_id = hashlib.sha256(encoded.encode()).hexdigest()
        db = self.store.db
        db.execute("BEGIN IMMEDIATE")
        try:
            bound = db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
            if bound and bound[0] != mode:
                raise ValueError("Use a separate database for each data source and replay/paper mode")
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('mode', ?)", (mode,))
            if db.execute("SELECT 1 FROM observations WHERE id=?", (observation_id,)).fetchone():
                db.execute("COMMIT")
                return {"status": "duplicate", "fills": 0}
            previous = db.execute(
                "SELECT event_time FROM observations ORDER BY event_time DESC LIMIT 1"
            ).fetchone()
            if previous and snapshot.observed_at <= timestamp(previous[0]):
                raise ValueError("Snapshots must advance strictly in time")
            self.store.event(snapshot.observed_at, "snapshot", {
                "id": observation_id, "source": snapshot.source, "mode": mode,
                "market": raw, "strategy": self.strategy.name,
                "strategy_config": getattr(self.strategy, "config", None).__dict__
                if getattr(self.strategy, "config", None) else {},
                "max_open_cost": self.max_open_cost, "max_quote_age": self.max_quote_age,
            })
            portfolio = self.store.portfolio()
            intents = self.strategy.decide(snapshot, portfolio)
            used = {}
            fills = 0
            for intent in intents:
                self.store.event(snapshot.observed_at, "intent", intent.__dict__)
                fills += self.execute(intent, snapshot, clock, used)
            # A missing quote never erases an existing position.
            quoted = {q.instrument: q for q in snapshot.quotes}
            for instrument in self.store.portfolio().positions:
                q = quoted.get(instrument)
                if q is None or q.expiry <= clock:
                    self.store.event(snapshot.observed_at, "attention", {
                        "instrument": instrument,
                        "reason": "missing-quote" if q is None else "expiry-requires-settlement",
                    })
            if not intents:
                self.store.event(snapshot.observed_at, "no-action", {"strategy": self.strategy.name})
            db.execute("INSERT INTO observations VALUES (?,?)",
                       (observation_id, snapshot.observed_at.isoformat()))
            db.execute("COMMIT")
            return {"status": "processed", "fills": fills, "intents": len(intents)}
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def execute(self, intent, snapshot, clock, used):
        q = find_quote(snapshot, intent.instrument)

        def reject(reason):
            self.store.event(snapshot.observed_at, "rejected", {
                "instrument": intent.instrument, "reason": reason,
            })
            return 0

        if q is None:
            return reject("unknown-instrument")
        if intent.side not in ("buy", "sell"):
            return reject("unsupported-side")
        quantity = number(intent.quantity)
        limit_price = number(intent.limit_price)
        if quantity <= ZERO or limit_price <= ZERO:
            return reject("invalid-size-or-limit")
        if quantity % q.amount_step:
            return reject("invalid-amount-step")
        if clock - q.observed_at > timedelta(seconds=self.max_quote_age) or q.observed_at > clock:
            return reject("stale-quote")
        if q.expiry <= clock:
            return reject("expired-instrument")
        price, size = (q.ask, q.ask_size) if intent.side == "buy" else (q.bid, q.bid_size)
        if price <= ZERO or size <= ZERO:
            return reject("no-executable-side")
        if (intent.side == "buy" and price > limit_price) or (
            intent.side == "sell" and price < limit_price
        ):
            return reject("limit-not-marketable")
        key = (q.instrument, intent.side)
        quote_time = q.observed_at.isoformat()
        prior = self.store.db.execute(
            "SELECT consumed FROM quote_liquidity WHERE instrument=? AND observed_at=? AND side=?",
            (q.instrument, quote_time, intent.side),
        ).fetchone()
        consumed = number(prior[0]) if prior else ZERO
        available = max(ZERO, size - consumed)
        filled = (min(quantity, available) / q.amount_step).to_integral_value(
            rounding=ROUND_DOWN
        ) * q.amount_step
        if filled <= ZERO:
            return reject("insufficient-depth")
        # Conservative minimum: real taker exceptions are not simulated.
        if filled < q.minimum_amount:
            return reject("below-minimum-amount")
        portfolio = self.store.portfolio()
        position = portfolio.positions.get(q.instrument)
        premium = filled * price * q.multiplier
        # Explicit paper fee estimate: spot notional fee capped by option premium,
        # plus one base fee per simulated fill. Not an account-specific fee quote.
        fee = min(filled * q.spot * q.multiplier * q.taker_fee_rate,
                  premium * q.fee_cap) + q.base_fee
        realized = ZERO
        if intent.side == "buy":
            cost = premium + fee
            if cost > portfolio.cash:
                return reject("insufficient-cash")
            if sum((p.cost for p in portfolio.positions.values()), ZERO) + cost > self.max_open_cost:
                return reject("open-premium-limit")
            new_quantity = filled + (position.quantity if position else ZERO)
            new_cost = cost + (position.cost if position else ZERO)
            opened = position.opened_at if position else snapshot.observed_at
            self.store.db.execute("INSERT OR REPLACE INTO positions VALUES (?,?,?,?)",
                                  (q.instrument, str(new_quantity), str(new_cost), opened.isoformat()))
            cash = portfolio.cash - cost
        else:
            if position is None or quantity > position.quantity:
                return reject("short-selling-not-supported")
            allocated = position.cost * filled / position.quantity
            realized = premium - fee - allocated
            cash = portfolio.cash + premium - fee
            if cash < ZERO:
                return reject("insufficient-cash-for-fee")
            remaining = position.quantity - filled
            if remaining == ZERO:
                self.store.db.execute("DELETE FROM positions WHERE instrument=?", (q.instrument,))
            else:
                self.store.db.execute("UPDATE positions SET quantity=?,cost=? WHERE instrument=?",
                                      (str(remaining), str(position.cost - allocated), q.instrument))
        self.store.db.execute("UPDATE account SET cash=? WHERE id=1", (str(cash),))
        used[key] = used.get(key, ZERO) + filled
        self.store.db.execute("INSERT OR REPLACE INTO quote_liquidity VALUES (?,?,?,?)",
                              (q.instrument, quote_time, intent.side, str(consumed + filled)))
        self.store.event(snapshot.observed_at, "fill", {
            "instrument": q.instrument, "side": intent.side, "requested": quantity,
            "quantity": filled, "unfilled_cancelled": quantity - filled,
            "price": price, "fee": fee, "realized_pnl": realized, "reason": intent.reason,
            "model": "top-of-book-immediate-cross-v1",
        })
        return 1
