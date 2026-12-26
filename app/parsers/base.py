from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Sequence

from app.parsers.types import NormalizedRow, RawRowLike


class StatementCheckError(ValueError):
    """The statement was recognised but the extracted rows cannot be trusted."""


class BankPdfParser(ABC):
    bank_code: str
    bank_name: str
    ifsc_prefix: str
    # Balance brought forward, when the statement prints it. Set by parse().
    opening_balance: Decimal | None = None

    def can_parse(self, raw_rows: Sequence[RawRowLike]) -> bool:
        return False

    @abstractmethod
    def parse(self, raw_rows: Sequence[RawRowLike]) -> list[NormalizedRow]:
        """Convert extracted raw rows into normalized bank statement rows."""

    def verify_against_text(self, rows: Sequence[NormalizedRow], text: str) -> None:
        """Cross-check rows against totals printed outside the transaction table."""

