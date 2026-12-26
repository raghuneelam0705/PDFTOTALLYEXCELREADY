from io import BytesIO
import re

import pandas as pd

from app.parsers.hdfc import HdfcPdfParser
from app.parsers.base import BankPdfParser, StatementCheckError
from app.parsers.registry import ParserRegistry
from app.parsers.sbi import SbiPdfParser
from app.services.pdf_extractor import extract_raw_rows_from_pdf
from app.services.validation import validate_running_balance

TALLY_COLUMNS = ["Date", "Particulars", "Debit", "Credit", "Balance"]
# The statement's own IFSC, printed in the page header.
IFSC_PATTERN = re.compile(r"IFSC(?:\s*Code)?\s*[:.-]?\s*([A-Z]{4})0[A-Z0-9#]{6}", re.IGNORECASE)
PARSER_REGISTRY = ParserRegistry()
PARSER_REGISTRY.register(HdfcPdfParser)
PARSER_REGISTRY.register(SbiPdfParser)


def parse_pdf_records(
    pdf_bytes: bytes, password: str = "", bank: str = ""
) -> tuple[list[dict[str, str]], BankPdfParser]:
    page_texts: list[str] = []
    raw_rows = extract_raw_rows_from_pdf(pdf_bytes, page_texts, password)
    text = "\n".join(page_texts)
    ifsc = IFSC_PATTERN.search(page_texts[0]) if page_texts else None
    statement_bank = ifsc.group(1).upper() if ifsc else None
    if statement_bank and statement_bank not in {
        parser_type.ifsc_prefix for parser_type in PARSER_REGISTRY.list_parser_types()
    }:
        supported = ", ".join(PARSER_REGISTRY.list_bank_codes())
        raise ValueError(
            f"This statement is from an unsupported bank (IFSC {statement_bank}). Supported banks: {supported}."
        )

    candidate_parsers: list[BankPdfParser] = []
    parser_types = PARSER_REGISTRY.list_parser_types()
    if bank:
        # The user chose the bank, so only that parser is used.
        if bank not in PARSER_REGISTRY.list_bank_codes():
            raise ValueError(f"Unsupported bank: {bank}.")
        detected = PARSER_REGISTRY.create(bank)
        if statement_bank and statement_bank != detected.ifsc_prefix:
            raise ValueError(
                f"This statement's IFSC is {statement_bank}, not {detected.bank_name}. Choose the right bank."
            )
        parser_types = []
    else:
        detected = PARSER_REGISTRY.detect(raw_rows)
    if detected is not None:
        candidate_parsers.append(detected)

    for parser_type in parser_types:
        if detected is not None and parser_type.bank_code == detected.bank_code:
            continue
        candidate_parsers.append(parser_type())

    parse_errors: list[str] = []
    for parser in candidate_parsers:
        try:
            normalized_rows = parser.parse(raw_rows)
            if normalized_rows:
                parser.verify_against_text(normalized_rows, text)
        except StatementCheckError as exc:
            if detected is not None and parser.bank_code == detected.bank_code:
                raise
            parse_errors.append(f"{parser.bank_code}: {exc}")
            continue
        except ValueError as exc:
            parse_errors.append(f"{parser.bank_code}: {exc}")
            continue

        if not normalized_rows:
            continue

        mismatches = validate_running_balance(normalized_rows)
        if mismatches:
            parse_errors.append(f"{parser.bank_code}: running balance validation failed")
            continue

        records = [row.to_record() for row in normalized_rows]
        cleaned: list[dict[str, str]] = []
        for record in records:
            cleaned.append(
                {
                    "Date": str(record.get("Date", "")).strip(),
                    "Particulars": str(record.get("Particulars", "")).strip(),
                    "Debit": str(record.get("Debit", "")).replace(",", "").strip(),
                    "Credit": str(record.get("Credit", "")).replace(",", "").strip(),
                    "Balance": str(record.get("Balance", "")).replace(",", "").strip(),
                    # Used for Tally export and review; not an Excel column.
                    "Reference": str(record.get("Reference", "")).strip(),
                }
            )
        return cleaned, parser

    supported = ", ".join(PARSER_REGISTRY.list_bank_codes())
    if parse_errors:
        raise ValueError(
            f"Unsupported bank statement format. Supported banks: {supported}. "
            f"Parser attempts: {' | '.join(parse_errors[:3])}"
        )
    raise ValueError(f"Unsupported bank statement format. Supported banks: {supported}")


def pdf_to_tally_records(pdf_bytes: bytes, password: str = "") -> list[dict[str, str]]:
    records, _ = parse_pdf_records(pdf_bytes, password)
    return records


def records_to_excel_bytes(records: list[dict[str, str]]) -> BytesIO:
    df = pd.DataFrame(records, columns=TALLY_COLUMNS).fillna("")

    # Keep all fields as plain strings for predictable import behavior.
    for column in TALLY_COLUMNS:
        df[column] = df[column].map(lambda v: str(v).replace(",", "") if v is not None else "")

    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Sheet1")
        # Statement text such as "=..." must stay text, never become a formula.
        for cells in writer.sheets["Sheet1"].iter_rows():
            for cell in cells:
                if isinstance(cell.value, str):
                    cell.data_type = "s"

    output.seek(0)
    return output


def pdf_to_excel_bytes(pdf_bytes: bytes, password: str = "") -> BytesIO:
    records = pdf_to_tally_records(pdf_bytes, password)
    return records_to_excel_bytes(records)
