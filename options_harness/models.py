"""Explicit decimal accounting and timestamped market observations."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional


ZERO = Decimal("0")


def number(value) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid decimal: %r" % value)
    if not result.is_finite():
        raise ValueError("Decimal must be finite")
    return result


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamps must include a timezone")
    return result.astimezone(timezone.utc)


@dataclass(frozen=True)
class Quote:
    instrument: str
    underlying: str
    kind: str
    strike: Decimal
    expiry: datetime
    observed_at: datetime
    bid: Decimal
    bid_size: Decimal
    ask: Decimal
    ask_size: Decimal
    mark: Decimal
    spot: Decimal
    iv: Decimal
    amount_step: Decimal
    minimum_amount: Decimal
    multiplier: Decimal
    taker_fee_rate: Decimal
    fee_cap: Decimal
    base_fee: Decimal

    @classmethod
    def parse(cls, raw):
        quote = cls(
            instrument=raw["instrument"],
            underlying=raw["underlying"],
            kind=raw["kind"],
            strike=number(raw["strike"]),
            expiry=timestamp(raw["expiry"]),
            observed_at=timestamp(raw["observed_at"]),
            **{key: number(raw[key]) for key in (
                "bid", "bid_size", "ask", "ask_size", "mark", "spot", "iv",
                "amount_step", "minimum_amount", "multiplier", "taker_fee_rate",
                "fee_cap", "base_fee",
            )}
        )
        if quote.kind not in ("C", "P"):
            raise ValueError("Option kind must be C or P")
        if not quote.instrument or not quote.underlying:
            raise ValueError("Instrument and underlying are required")
        for key in ("strike", "spot", "amount_step", "minimum_amount", "multiplier"):
            if getattr(quote, key) <= ZERO:
                raise ValueError("%s must be positive" % key)
        for key in ("bid", "ask", "bid_size", "ask_size", "mark", "iv",
                    "taker_fee_rate", "fee_cap", "base_fee"):
            if getattr(quote, key) < ZERO:
                raise ValueError("%s cannot be negative" % key)
        if quote.bid > ZERO and quote.ask > ZERO and quote.bid > quote.ask:
            raise ValueError("Crossed option quote")
        return quote


@dataclass(frozen=True)
class Intent:
    instrument: str
    side: str
    quantity: Decimal
    limit_price: Decimal
    reason: str


@dataclass(frozen=True)
class Position:
    instrument: str
    quantity: Decimal
    cost: Decimal
    opened_at: datetime


@dataclass(frozen=True)
class Portfolio:
    cash: Decimal
    positions: dict


@dataclass(frozen=True)
class Snapshot:
    observed_at: datetime
    quotes: tuple
    source: str

    @classmethod
    def parse(cls, raw):
        if raw.get("schema_version") != 1:
            raise ValueError("Expected snapshot schema_version 1")
        at = timestamp(raw["observed_at"])
        quotes = tuple(Quote.parse(item) for item in raw["quotes"])
        if len({q.instrument for q in quotes}) != len(quotes):
            raise ValueError("Duplicate instrument in snapshot")
        if any(q.observed_at > at for q in quotes):
            raise ValueError("Quote timestamp is later than snapshot timestamp")
        source = raw["source"]
        if source not in ("synthetic", "derive-v3"):
            raise ValueError("Unknown snapshot source")
        return cls(at, quotes, source)


def find_quote(snapshot: Snapshot, instrument: str) -> Optional[Quote]:
    return next((q for q in snapshot.quotes if q.instrument == instrument), None)
