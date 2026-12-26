"""TallyPrime voucher XML.

Structure follows Tally's published samples:
- envelope (HEADER/TALLYREQUEST=Import, TYPE=Data, ID=Vouchers):
  https://help.tallysolutions.com/sample-xml/
- Payment voucher with ALLLEDGERENTRIES.LIST, debit = ISDEEMEDPOSITIVE Yes and a
  negative AMOUNT:
  https://help.tallysolutions.com/article/DeveloperReference/integration-capabilities/case_study_1.htm
- unique REMOTEID per voucher: https://help.tallysolutions.com/import-data-faq/

No Receipt or Contra sample is published; they use the same debit/credit rule.
Ledger masters are never written, so Tally cannot create missing ledgers from this file.
"""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel

AMOUNT_PATTERN = re.compile(r"\d{1,13}(?:\.\d{1,2})?")
BALANCE_PATTERN = re.compile(r"-?\d{1,13}(?:\.\d{1,2})?")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
ALLOWED_TYPES = {"debit": ("Payment", "Contra"), "credit": ("Receipt", "Contra")}
ID_NAMESPACE = uuid.UUID("6f1c0b52-3a7e-4f0e-9a51-6d2b7c1e4a90")


class TallyRow(BaseModel):
    date: str
    narration: str = ""
    reference: str = ""
    debit: str = ""
    credit: str = ""
    balance: str = ""
    voucher_type: str = ""
    ledger: str = ""
    include: bool = True


class TallyRequest(BaseModel):
    file_name: str = "statement.pdf"
    bank_ledger: str = ""
    ledger_names: list[str] = []
    opening_balance: str = ""
    confirmed: bool = False
    accept_balance_mismatch: bool = False
    rows: list[TallyRow]


class TallyValidationError(ValueError):
    def __init__(self, errors: list[dict[str, object]]) -> None:
        super().__init__("; ".join(str(error["message"]) for error in errors))
        self.errors = errors


@dataclass(frozen=True)
class Entry:
    ledger: str
    debit: bool
    amount: Decimal

    @property
    def signed_amount(self) -> Decimal:
        return -self.amount if self.debit else self.amount


@dataclass(frozen=True)
class Voucher:
    remote_id: str
    date: str
    voucher_type: str
    narration: str
    entries: tuple[Entry, ...]


def is_balanced(entries: tuple[Entry, ...]) -> bool:
    return len(entries) >= 2 and sum((e.signed_amount for e in entries), Decimal("0")) == 0


def _clean(text: str) -> str:
    return " ".join(CONTROL_CHARACTERS.sub(" ", text).split())


def _number(value: str, pattern: re.Pattern[str]) -> Decimal | None:
    cleaned = value.replace(",", "").strip()
    return Decimal(cleaned) if pattern.fullmatch(cleaned) else None


def build_vouchers(request: TallyRequest) -> list[Voucher]:
    errors: list[dict[str, object]] = []

    def fail(message: str, row: int | None = None, kind: str = "invalid") -> None:
        text = f"Row {row}: {message}" if row else message
        errors.append({"row": row, "kind": kind, "message": text})

    bank = _clean(request.bank_ledger)
    known = {_clean(name).casefold(): _clean(name) for name in request.ledger_names if _clean(name)}
    if not bank:
        fail("Enter the name of the bank ledger in Tally.")
    elif known and bank.casefold() not in known:
        fail(f"Bank ledger '{bank}' is not in your ledger list.")
    bank = known.get(bank.casefold(), bank)
    if not request.confirmed:
        fail("Confirm that you have checked the voucher types and ledgers.")

    vouchers: list[Voucher] = []
    seen: Counter[str] = Counter()
    previous_balance = _number(request.opening_balance, BALANCE_PATTERN)

    for number, row in enumerate(request.rows, start=1):
        debit = _number(row.debit, AMOUNT_PATTERN) if row.debit.strip() else None
        credit = _number(row.credit, AMOUNT_PATTERN) if row.credit.strip() else None
        balance = _number(row.balance, BALANCE_PATTERN)

        # The balance chain covers skipped rows too: they still moved the bank balance.
        if previous_balance is not None and balance is not None and not request.accept_balance_mismatch:
            expected = previous_balance + (credit or 0) - (debit or 0)
            if expected != balance:
                fail(
                    f"amounts give a balance of {expected}, but the statement shows {balance}.",
                    number,
                    "balance",
                )
        previous_balance = balance

        if not row.include:
            continue

        if bool(row.debit.strip()) == bool(row.credit.strip()):
            fail("enter either a debit or a credit, not both.", number)
            continue
        direction = "debit" if row.debit.strip() else "credit"
        amount = debit if direction == "debit" else credit
        if amount is None or amount <= 0:
            fail("the amount must be a positive number with at most 2 decimals.", number)
            continue

        try:
            date = datetime.strptime(row.date.strip(), "%d-%m-%Y")
        except ValueError:
            fail("the date must be in DD-MM-YYYY form.", number)
            continue

        voucher_type = row.voucher_type.strip()
        if voucher_type not in ALLOWED_TYPES[direction]:
            allowed = " or ".join(ALLOWED_TYPES[direction])
            fail(f"choose {allowed} for a {direction}.", number)
            continue

        ledger = _clean(row.ledger)
        if not ledger:
            fail("choose a ledger.", number)
            continue
        if ledger.casefold() == bank.casefold():
            fail("the ledger must be different from the bank ledger.", number)
            continue
        if known and ledger.casefold() not in known:
            fail(f"ledger '{ledger}' is not in your ledger list.", number)
            continue
        ledger = known.get(ledger.casefold(), ledger)

        # Money out: the other ledger is debited and the bank credited. Money in: reverse.
        debit_ledger, credit_ledger = (ledger, bank) if direction == "debit" else (bank, ledger)
        entries = (Entry(debit_ledger, True, amount), Entry(credit_ledger, False, amount))
        if not is_balanced(entries):
            fail("the voucher does not balance.", number)
            continue

        reference = _clean(row.reference)
        narration = _clean(row.narration)
        if reference and reference not in narration:
            narration = f"{narration} Ref: {reference}".strip()

        # Built from statement facts, not from mapping or narration, so that exporting
        # the same transaction again gives the same ID.
        identity = "|".join(
            [bank.casefold(), date.strftime("%Y%m%d"), direction, f"{amount:.2f}", str(balance), reference]
        )
        seen[identity] += 1
        remote_id = str(uuid.uuid5(ID_NAMESPACE, f"{identity}|{seen[identity]}"))
        vouchers.append(Voucher(remote_id, date.strftime("%Y%m%d"), voucher_type, narration, entries))

    if not vouchers and not errors:
        fail("No transactions are selected for export.")
    if errors:
        raise TallyValidationError(errors)
    return vouchers


def vouchers_to_xml(vouchers: list[Voucher]) -> bytes:
    envelope = ET.Element("ENVELOPE")
    header = ET.SubElement(envelope, "HEADER")
    for tag, value in (("VERSION", "1"), ("TALLYREQUEST", "Import"), ("TYPE", "Data"), ("ID", "Vouchers")):
        ET.SubElement(header, tag).text = value

    body = ET.SubElement(envelope, "BODY")
    ET.SubElement(body, "DESC")
    data = ET.SubElement(body, "DATA")

    for voucher in vouchers:
        message = ET.SubElement(data, "TALLYMESSAGE")
        node = ET.SubElement(
            message,
            "VOUCHER",
            REMOTEID=voucher.remote_id,
            VCHTYPE=voucher.voucher_type,
            ACTION="Create",
        )
        ET.SubElement(node, "DATE").text = voucher.date
        ET.SubElement(node, "VOUCHERTYPENAME").text = voucher.voucher_type
        ET.SubElement(node, "NARRATION").text = voucher.narration
        for entry in voucher.entries:
            line = ET.SubElement(node, "ALLLEDGERENTRIES.LIST")
            ET.SubElement(line, "LEDGERNAME").text = entry.ledger
            ET.SubElement(line, "ISDEEMEDPOSITIVE").text = "Yes" if entry.debit else "No"
            ET.SubElement(line, "AMOUNT").text = f"{entry.signed_amount:.2f}"

    ET.indent(envelope)
    # ASCII output writes non-English characters as numeric entities.
    return ET.tostring(envelope, encoding="us-ascii", xml_declaration=True)
