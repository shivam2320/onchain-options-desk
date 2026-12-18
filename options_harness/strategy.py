"""Strategies propose intents; they never mutate account state or submit orders."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_DOWN
from typing import Protocol

from .models import Intent, Portfolio, Snapshot, ZERO, number


class Strategy(Protocol):
    name: str

    def decide(self, snapshot: Snapshot, portfolio: Portfolio) -> list:
        ...


@dataclass(frozen=True)
class LongCallConfig:
    underlying: str = "ETH"
    premium_budget: Decimal = Decimal("200")
    max_iv: Decimal = Decimal("0.65")
    min_days: int = 7
    max_days: int = 30
    take_profit: Decimal = Decimal("0.30")
    stop_loss: Decimal = Decimal("0.25")
    exit_days: int = 2

    @classmethod
    def parse(cls, raw):
        allowed = set(cls.__dataclass_fields__)
        if set(raw) - allowed:
            raise ValueError("Unknown strategy config fields: %s" % (set(raw) - allowed))
        values = dict(raw)
        for key in ("premium_budget", "max_iv", "take_profit", "stop_loss"):
            if key in values:
                values[key] = number(values[key])
        cfg = cls(**values)
        if cfg.premium_budget <= ZERO or cfg.max_iv <= ZERO:
            raise ValueError("Budget and max_iv must be positive")
        for key in ("min_days", "max_days", "exit_days"):
            if type(getattr(cfg, key)) is not int:
                raise ValueError("%s must be an integer" % key)
        if not 0 <= cfg.exit_days < cfg.min_days <= cfg.max_days:
            raise ValueError("Require 0 <= exit_days < min_days <= max_days")
        if cfg.take_profit <= ZERO or not ZERO < cfg.stop_loss < 1:
            raise ValueError("Invalid profit/loss thresholds")
        if not cfg.underlying:
            raise ValueError("Underlying is required")
        return cfg


class LongCallStrategy:
    """Illustrative rules, not an assertion of trading edge.

    Buy one near-ATM call when venue IV <= threshold. Exit using executable bid,
    a profit/loss threshold, or proximity to expiry. A premium budget excludes
    fees; the execution layer separately checks total cash and risk.
    """

    name = "long-call-v1"

    def __init__(self, config=None):
        self.config = config or LongCallConfig()

    def decide(self, snapshot, portfolio):
        cfg = self.config
        exits = []
        for q in snapshot.quotes:
            position = portfolio.positions.get(q.instrument)
            if position is None or q.bid <= ZERO or q.bid_size <= ZERO:
                continue
            bid_value = position.quantity * q.bid * q.multiplier
            change = bid_value / position.cost - 1
            reason = None
            if q.expiry - snapshot.observed_at <= timedelta(days=cfg.exit_days):
                reason = "expiry-window"
            elif change >= cfg.take_profit:
                reason = "take-profit"
            elif change <= -cfg.stop_loss:
                reason = "stop-loss"
            if reason:
                exits.append(Intent(q.instrument, "sell", position.quantity, q.bid, reason))
        if portfolio.positions:
            return exits

        candidates = [
            q for q in snapshot.quotes
            if q.underlying == cfg.underlying and q.kind == "C"
            and timedelta(days=cfg.min_days) <= q.expiry - snapshot.observed_at
            <= timedelta(days=cfg.max_days)
            and ZERO < q.iv <= cfg.max_iv and q.ask > ZERO and q.ask_size > ZERO
            and snapshot.observed_at - q.observed_at <= timedelta(seconds=30)
        ]
        if not candidates:
            return []
        q = min(candidates, key=lambda q: (abs(q.strike / q.spot - 1), q.expiry, q.instrument))
        units = cfg.premium_budget / (q.ask * q.multiplier)
        quantity = (units / q.amount_step).to_integral_value(rounding=ROUND_DOWN) * q.amount_step
        if quantity < q.minimum_amount:
            return []
        return [Intent(q.instrument, "buy", quantity, q.ask, "iv-below-threshold")]
