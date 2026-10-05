"""Exact numeric and identity primitives; canonical precision is not venue precision."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

PRICE_SCALE = 1_000_000
MAX_QUANTITY = 2**63 - 1
_PRICE = re.compile(r"(?:0(?:\.[0-9]{1,6})?|1(?:\.0{1,6})?)\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")


class DomainError(ValueError):
    """Input violates a canonical invariant; messages omit raw values."""


@dataclass(frozen=True, slots=True, order=True)
class Price:
    """A probability/one-SUSQie binary price in millionths, from 0 to 1 inclusive."""

    ticks: int

    def __post_init__(self) -> None:
        if type(self.ticks) is not int or not 0 <= self.ticks <= PRICE_SCALE:
            raise DomainError("Price must be integer millionths within [0, 1]")

    @classmethod
    def from_string(cls, value: str) -> Price:
        """Parse fixed decimal syntax without rounding or ambient Decimal context."""
        if not isinstance(value, str) or not _PRICE.fullmatch(value):
            raise DomainError("Price requires fixed decimal text with at most six places")
        whole, _, fraction = value.partition(".")
        return cls(int(whole) * PRICE_SCALE + int(fraction.ljust(6, "0")))

    def complement(self) -> Price:
        return Price(PRICE_SCALE - self.ticks)

    def decimal(self) -> Decimal:
        return _scaled_decimal(self.ticks)

    def cost(self, quantity: Quantity) -> Decimal:
        """Exact notional for whole shares, independent of global decimal precision."""
        if not isinstance(quantity, Quantity):
            raise DomainError("Cost requires a validated quantity")
        return _scaled_decimal(self.ticks * quantity.units)


def _scaled_decimal(value: int) -> Decimal:
    whole, fraction = divmod(value, PRICE_SCALE)
    return Decimal(f"{whole}.{fraction:06d}")


@dataclass(frozen=True, slots=True, order=True)
class Quantity:
    """Nonnegative whole shares; fractional venue quantities require explicit modeling."""

    units: int

    def __post_init__(self) -> None:
        if type(self.units) is not int or not 0 <= self.units <= MAX_QUANTITY:
            raise DomainError("Quantity must be a nonnegative signed-64-bit integer")


@dataclass(frozen=True, slots=True)
class FractionalFillQuantity:
    """Exact fractional executions; order requests still require whole Quantity."""

    units: Decimal

    def __post_init__(self) -> None:
        exponent = self.units.as_tuple().exponent if isinstance(self.units, Decimal) else None
        if (
            not isinstance(self.units, Decimal)
            or not self.units.is_finite()
            or not 0 < self.units <= MAX_QUANTITY
            or self.units == self.units.to_integral_value()
            or not isinstance(exponent, int)
            or exponent < -18
        ):
            raise DomainError("Fractional fills require a bounded exact Decimal")


def fill_quantity(value: int | Decimal) -> Quantity | FractionalFillQuantity:
    """Preserve existing whole-share encoding while retaining every fractional fill."""
    if type(value) is int:
        return Quantity(value)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise DomainError("Fill quantity requires an exact number")
    if value == value.to_integral_value():
        return Quantity(int(value))
    return FractionalFillQuantity(value)


def encoded_fill_quantity(quantity: Quantity | FractionalFillQuantity) -> int | str:
    return quantity.units if isinstance(quantity, Quantity) else format(quantity.units, "f")


def decoded_fill_quantity(value: object) -> Quantity | FractionalFillQuantity:
    if type(value) is int:
        return Quantity(value)
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}\.[0-9]{1,18}", value):
        return FractionalFillQuantity(Decimal(value))
    raise DomainError("Invalid recorded fill quantity")


class Venue(StrEnum):
    SUSQ = "susq"
    KALSHI = "kalshi"
    POLYMARKET = "polymarket"


class Office(StrEnum):
    HOUSE = "house"
    SENATE = "senate"
    GOVERNOR = "governor"
    HOUSE_CONTROL = "house_control"
    SENATE_CONTROL = "senate_control"


class Party(StrEnum):
    DEMOCRATIC = "democratic"
    REPUBLICAN = "republican"
    INDEPENDENT = "independent"


@dataclass(frozen=True, slots=True)
class Identifier:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not _IDENTIFIER.fullmatch(self.value):
            raise DomainError("Invalid canonical identifier")


@dataclass(frozen=True, slots=True)
class MarketKey:
    election_date: date
    office: Office
    jurisdiction: str
    district: str | None
    party: Party
    variant: str = "party_winner"

    def __post_init__(self) -> None:
        if type(self.election_date) is not date:
            raise DomainError("Election date must be a date without time")
        if not isinstance(self.office, Office) or not isinstance(self.party, Party):
            raise DomainError("Office and party require enum types")
        if not isinstance(self.jurisdiction, str) or not re.fullmatch(
            r"[A-Z]{2}", self.jurisdiction
        ):
            raise DomainError("Jurisdiction must be a two-letter uppercase code")
        if self.office == Office.HOUSE:
            if not isinstance(self.district, str) or not re.fullmatch(r"[0-9]{2}", self.district):
                raise DomainError("House districts must be two digits; 00 denotes at-large")
        elif self.district is not None:
            raise DomainError("District is only valid for a House race")
        if self.office in (Office.HOUSE_CONTROL, Office.SENATE_CONTROL):
            if self.jurisdiction != "US":
                raise DomainError("Chamber control requires US jurisdiction")
        elif self.jurisdiction == "US":
            raise DomainError("Individual races require a state jurisdiction")
        Identifier(self.variant)

    def stable_key(self) -> str:
        """Canonical JSON-style identity components, never derived from market titles."""
        return "|".join(
            (
                self.election_date.isoformat(),
                self.office.value,
                self.jurisdiction,
                self.district or "-",
                self.party.value,
                self.variant,
            )
        )


def utc(value: datetime) -> datetime:
    """Reject naive timestamps; store aware timestamps in UTC."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Timestamp must be timezone-aware")
    return value.astimezone(UTC)
