from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Sequence

from app.parsers.base import BankPdfParser, StatementCheckError
from app.parsers.types import NormalizedRow, RawRowLike

DATE_PATTERN = re.compile(r"^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$")
NUMBER_PATTERN = re.compile(r"^-?[0-9][0-9,]*(?:\.\d+)?(?:\s*(?:CR|DR))?$", re.IGNORECASE)
LEADING_DATE_PATTERN = re.compile(r"^\d{1,2}(?:[/.-]\d{1,2}[/.-]|[\s-]+[A-Za-z]{3,9}[\s-]+)\d{2,4}\b")
MONEY_PATTERN = re.compile(r"\d\.\d{2}(?!\d)")
FOOTER_PATTERN = re.compile(r"^(?:\*-*END OF STATEMENT-*\*|Page no\.?\s*\d+)$", re.IGNORECASE)
# The two value lines of SBI's "Statement Summary" block, as pdfplumber reads them.
SUMMARY_PATTERN = re.compile(
    r"Statement Summary.*?"
    r"^(?P<debits>[\d,]+\.\d{2}) (?P<credits>[\d,]+\.\d{2}) [\d,]+\.\d{2}(?:CR|DR)?\s*\n"
    r"[\d,]+\.\d{2}(?:CR|DR)? (?P<debit_count>\d+) (?P<credit_count>\d+)\s*$",
    re.DOTALL | re.MULTILINE,
)


@dataclass
class _ColumnMap:
    date_idx: int = 0
    particulars_idx: int = 2
    reference_idx: int = -1
    withdrawal_idx: int = 3
    deposit_idx: int = 4
    balance_idx: int = 5


@dataclass
class _PendingTxn:
    date: str
    particulars: str
    debit: Decimal | None
    credit: Decimal | None
    balance: Decimal
    reference: str = ""


class SbiPdfParser(BankPdfParser):
    bank_code = "sbi"
    bank_name = "State Bank of India"
    ifsc_prefix = "SBIN"

    def can_parse(self, raw_rows: Sequence[RawRowLike]) -> bool:
        joined = " ".join(_compact_text(row).lower() for row in raw_rows[:60])
        squashed = re.sub(r"[^a-z0-9]+", "", joined)
        if "statebankofindia" in squashed:
            return True
        if "hdfcbank" in squashed:
            return False

        has_columns = (
            ("withdrawal" in joined or "debit" in joined)
            and ("deposit" in joined or "credit" in joined)
            and "balance" in joined
        )
        looks_like_hdfc = "valuedt" in squashed or "withdrawalamt" in squashed or "chqrefno" in squashed
        return has_columns and not looks_like_hdfc

    def parse(self, raw_rows: Sequence[RawRowLike]) -> list[NormalizedRow]:
        if not raw_rows:
            return []

        columns = _ColumnMap()
        parsed: list[NormalizedRow] = []
        pending: _PendingTxn | None = None
        opening: Decimal | None = None
        closing: Decimal | None = None

        for row in raw_rows:
            cells = _cells(row)
            if not cells:
                continue

            header_map = _derive_column_map_from_header(cells)
            if header_map:
                columns = header_map
                continue

            labels = {cell.upper() for cell in cells}
            if "BROUGHT FORWARD" in labels:
                if opening is None and not parsed and not pending:
                    opening = _parse_amount_required(_cell(cells, columns.balance_idx))
                continue
            if "CLOSING BALANCE" in labels:
                closing = _parse_amount_required(_cell(cells, columns.balance_idx))
                if pending:
                    parsed.append(_to_normalized_row(pending))
                    pending = None
                continue
            if any(FOOTER_PATTERN.match(cell) for cell in cells):
                continue

            if _is_transaction_start(cells, columns):
                if pending:
                    parsed.append(_to_normalized_row(pending))

                pending = _create_pending_transaction(cells, columns)
                continue

            if _looks_like_unread_transaction(cells, columns):
                page = row.get("page", "?")  # type: ignore[attr-defined]
                raise StatementCheckError(
                    f"A line on page {page} looks like a transaction but could not be read."
                )

            if pending:
                continuation = _extract_continuation_text(cells, columns)
                if continuation:
                    pending.particulars = f"{pending.particulars} {continuation}".strip()

        if pending:
            parsed.append(_to_normalized_row(pending))

        self.opening_balance = opening
        _check_closing(parsed, closing)
        return parsed

    def verify_against_text(self, rows: Sequence[NormalizedRow], text: str) -> None:
        summary = SUMMARY_PATTERN.search(text)
        if summary is None:
            return

        for label, attr, count_key, total_key in (
            ("debit", "debit", "debit_count", "debits"),
            ("credit", "credit", "credit_count", "credits"),
        ):
            amounts = [value for row in rows if (value := getattr(row, attr)) is not None]
            expected_count = int(summary.group(count_key))
            expected_total = _parse_amount_required(summary.group(total_key))
            if len(amounts) != expected_count or sum(amounts, Decimal("0")) != expected_total:
                raise StatementCheckError(
                    f"The statement summary shows {expected_count} {label}s totalling {expected_total}, "
                    f"but {len(amounts)} totalling {sum(amounts, Decimal('0'))} were read."
                )


def _looks_like_unread_transaction(cells: list[str], columns: _ColumnMap) -> bool:
    first = cells[0] if cells else ""
    if LEADING_DATE_PATTERN.match(first):
        return any(MONEY_PATTERN.search(cell) for cell in [first[10:], *cells[1:]])

    debit = _cell(cells, columns.withdrawal_idx)
    credit = _cell(cells, columns.deposit_idx)
    balance = _cell(cells, columns.balance_idx)
    has_one_amount = bool(MONEY_PATTERN.search(debit)) != bool(MONEY_PATTERN.search(credit))
    return has_one_amount and bool(MONEY_PATTERN.search(balance))


def _check_closing(rows: list[NormalizedRow], closing: Decimal | None) -> None:
    if rows and closing is not None and rows[-1].balance != closing:
        raise StatementCheckError(
            f"The last transaction balance {rows[-1].balance} does not match the closing balance {closing}."
        )



def _cells(row: RawRowLike) -> list[str]:
    raw_cells = row.get("cells")  # type: ignore[attr-defined]
    if isinstance(raw_cells, list):
        return [str(cell).strip() for cell in raw_cells]
    text = str(row.get("text", "")).strip()  # type: ignore[attr-defined]
    return [segment.strip() for segment in text.split("|")] if text else []


def _compact_text(row: RawRowLike) -> str:
    cells = _cells(row)
    if cells:
        return " ".join(cells)
    return str(row.get("text", ""))  # type: ignore[attr-defined]


def _derive_column_map_from_header(cells: list[str]) -> _ColumnMap | None:
    lowered = [cell.lower() for cell in cells]
    if not any("balance" in cell for cell in lowered):
        return None
    if not any("withdraw" in cell or "debit" in cell for cell in lowered):
        return None
    if not any("deposit" in cell or "credit" in cell for cell in lowered):
        return None

    mapping = _ColumnMap()
    mapping.reference_idx = -99  # only read a column the header names
    for idx, token in enumerate(lowered):
        if "date" in token and "value" not in token:
            mapping.date_idx = idx
        elif "description" in token or "narration" in token or "particular" in token:
            mapping.particulars_idx = idx
        elif "ref" in token or "cheque" in token or "chq" in token:
            mapping.reference_idx = idx
        elif "withdraw" in token or "debit" in token:
            mapping.withdrawal_idx = idx
        elif "deposit" in token or "credit" in token:
            mapping.deposit_idx = idx
        elif "balance" in token:
            mapping.balance_idx = idx
    return mapping


def _is_transaction_start(cells: list[str], columns: _ColumnMap) -> bool:
    date_cell = _cell(cells, columns.date_idx)
    if not DATE_PATTERN.match(date_cell):
        return False
    balance_cell = _cell(cells, columns.balance_idx)
    return bool(balance_cell and NUMBER_PATTERN.match(balance_cell))


def _create_pending_transaction(cells: list[str], columns: _ColumnMap) -> _PendingTxn:
    date = _normalize_date(_cell(cells, columns.date_idx))
    particulars = _cell(cells, columns.particulars_idx)
    debit = _parse_amount_optional(_cell(cells, columns.withdrawal_idx))
    credit = _parse_amount_optional(_cell(cells, columns.deposit_idx))
    balance = _parse_amount_required(_cell(cells, columns.balance_idx))

    if (debit is None) == (credit is None):
        raise ValueError(
            f"SBI parse error on {date}: exactly one of withdrawal/deposit should be set."
        )

    # Without a header row there is no known reference column.
    reference = _cell(cells, columns.reference_idx) if columns.reference_idx >= 0 else ""

    return _PendingTxn(
        date=date,
        particulars=particulars,
        debit=debit,
        credit=credit,
        balance=balance,
        reference=" ".join(reference.split()),
    )


def _extract_continuation_text(cells: list[str], columns: _ColumnMap) -> str:
    if _is_transaction_start(cells, columns):
        return ""

    description = _cell(cells, columns.particulars_idx)
    if description:
        return description

    non_numeric = [
        token
        for token in cells
        if token and not DATE_PATTERN.match(token) and not NUMBER_PATTERN.match(token)
    ]
    return " ".join(non_numeric).strip()


def _to_normalized_row(txn: _PendingTxn) -> NormalizedRow:
    return NormalizedRow(
        date=txn.date,
        particulars=txn.particulars.strip(),
        debit=txn.debit,
        credit=txn.credit,
        balance=txn.balance,
        reference=txn.reference,
    )


def _cell(cells: list[str], idx: int) -> str:
    if idx < 0:
        idx = len(cells) + idx
    if 0 <= idx < len(cells):
        return cells[idx].strip()
    return ""


def _normalize_date(raw_date: str) -> str:
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(raw_date, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    raise ValueError(f"Unsupported date format: {raw_date}")


def _parse_amount_optional(raw_amount: str) -> Decimal | None:
    cleaned = raw_amount.strip()
    if not cleaned or cleaned == "-":
        return None
    return _parse_amount_required(cleaned)


def _parse_amount_required(raw_amount: str) -> Decimal:
    cleaned = raw_amount.strip().replace(",", "")
    suffix = ""
    upper = cleaned.upper()
    if upper.endswith("CR") or upper.endswith("DR"):
        suffix = upper[-2:]
        cleaned = cleaned[:-2].strip()

    try:
        value = Decimal(cleaned)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid amount value: {raw_amount}") from exc

    if suffix == "DR":
        return -abs(value)
    return abs(value)
