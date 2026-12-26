"""Regression tests. All data is made up. Run: python -m unittest"""

import unittest
from unittest import mock

import openpyxl

from app.services import converter
from tests.pdf_fixture import build_pdf, encrypt_pdf

HEADER = ["Post Date", "Value Date", "Description", "Ref", "Debit", "Credit", "Balance"]
FORWARD = ["", "", "BROUGHT FORWARD", "", "", "", "1,000.00CR"]
CREDIT = ["01-06-2025", "01-06-2025", "UPI IN", "1", "", "500.00", "1,500.00CR"]
DEBIT = ["02-06-2025", "02-06-2025", "NEFT OUT", "2", "2,000.00", "", "500.00DR"]
CLOSING = ["", "", "CLOSING BALANCE", "", "", "", "500.00DR"]
BANK = ["STATE BANK OF INDIA", "IFSC Code : SBIN0000000"]
SUMMARY = [
    "Statement Summary : 01-06-2025 To 30-06-2025",
    "2,000.00 500.00 500.00DR",
    "1,000.00CR 1 1",
]
EXPECTED = [
    {"Date": "01-06-2025", "Particulars": "UPI IN", "Debit": "", "Credit": "500.00", "Balance": "1500.00", "Reference": "1"},
    {"Date": "02-06-2025", "Particulars": "NEFT OUT", "Debit": "2000.00", "Credit": "", "Balance": "-500.00", "Reference": "2"},
]


def parse_pdf(table=(HEADER, FORWARD, CREDIT, DEBIT, CLOSING), header=BANK, footer=SUMMARY):
    records, parser = converter.parse_pdf_records(build_pdf(header, list(table), footer))
    return records, parser.bank_code


def parse_rows(rows):
    raw = [{"page": 1, "cells": cells, "text": " | ".join(cells)} for cells in rows]
    with mock.patch.object(converter, "extract_raw_rows_from_pdf", lambda data, texts=None, password='': raw):
        return converter.parse_pdf_records(b"unused")


def sheet(records):
    return openpyxl.load_workbook(converter.records_to_excel_bytes(records)).active


class SbiTests(unittest.TestCase):
    def test_reads_every_transaction(self):
        self.assertEqual(parse_pdf(), (EXPECTED, "sbi"))

    def test_footer_text_is_not_merged_into_last_description(self):
        rows = [HEADER, CREDIT, DEBIT, CLOSING, ["*---END OF STATEMENT---*"], ["Page no. 2"]]
        records, _ = parse_rows(rows)
        self.assertEqual(records, EXPECTED)

    def test_wrapped_description_is_kept(self):
        records, _ = parse_rows([HEADER, CREDIT, ["", "", "FROM SOMEONE", "", "", "", ""], DEBIT])
        self.assertEqual(records[0]["Particulars"], "UPI IN FROM SOMEONE")

    def test_unreadable_transaction_is_rejected(self):
        for bad in (
            ["02 Jun 2025", "02 Jun 2025", "x", "", "2,000.00", "", "500.00DR"],
            ["", "", "x", "", "2,000.00", "", "500.00DR"],
            ["02-06-2025 NEFT OUT 2,000.00 500.00DR"],
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "could not be read"):
                parse_rows([HEADER, FORWARD, CREDIT, bad])

    def test_first_row_difference_is_reported_for_review_not_blocked(self):
        off_by_a_paisa = [*CREDIT[:6], "1,499.99CR"]
        debit = [*DEBIT[:6], "500.01DR"]
        closing = [*CLOSING[:6], "500.01DR"]
        pdf = build_pdf(BANK, [HEADER, FORWARD, off_by_a_paisa, debit, closing], [])
        records, parser = converter.parse_pdf_records(pdf)
        self.assertEqual(records[0]["Balance"], "1499.99")
        self.assertEqual(str(parser.opening_balance), "1000.00")

    def test_missing_last_row_fails_closing_balance(self):
        with self.assertRaisesRegex(ValueError, "closing balance"):
            parse_pdf((HEADER, FORWARD, CREDIT, CLOSING), footer=[])

    def test_summary_totals_must_match(self):
        with self.assertRaisesRegex(ValueError, "statement summary"):
            parse_pdf((HEADER, CREDIT), footer=SUMMARY)


class OtherInputTests(unittest.TestCase):
    def test_unsupported_bank_is_not_read_as_sbi(self):
        with self.assertRaisesRegex(ValueError, "unsupported bank"):
            parse_pdf(header=["CANARA BANK", "IFSC Code : CNRB0000000"])

    def test_invalid_pdf_gives_readable_error(self):
        with self.assertRaisesRegex(ValueError, "Could not read this PDF"):
            converter.parse_pdf_records(b"not a pdf")

    def test_hdfc_table_still_parses(self):
        rows = [
            ["HDFC BANK"],
            ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"],
            ["01/06/25", "UPI IN", "R1", "01/06/25", "", "500.00", "1,500.00"],
            ["02/06/25", "NEFT OUT", "R2", "02/06/25", "200.00", "", "1,300.00"],
        ]
        records, parser = parse_rows(rows)
        self.assertEqual(parser.bank_code, "hdfc")
        self.assertEqual([r["Particulars"] for r in records], ["UPI IN R1", "NEFT OUT R2"])
        self.assertEqual([r["Balance"] for r in records], ["1500.00", "1300.00"])


class PasswordTests(unittest.TestCase):
    PDF = encrypt_pdf(build_pdf(BANK, [HEADER, FORWARD, CREDIT, DEBIT, CLOSING], SUMMARY), "s3cret")

    def test_correct_password_opens_the_statement(self):
        records, _ = converter.parse_pdf_records(self.PDF, "s3cret")
        self.assertEqual(records, EXPECTED)

    def test_missing_or_wrong_password_is_explained(self):
        for password in ("", "wrong"):
            with self.subTest(password=password), self.assertRaisesRegex(ValueError, "password-protected"):
                converter.parse_pdf_records(self.PDF, password)


class ExcelTests(unittest.TestCase):
    def test_columns_and_values_are_unchanged(self):
        values = [list(row) for row in sheet(EXPECTED).iter_rows(values_only=True)]
        self.assertEqual(values[0], ["Date", "Particulars", "Debit", "Credit", "Balance"])
        self.assertEqual([[v or "" for v in row] for row in values[1:]], [[r[c] for c in converter.TALLY_COLUMNS] for r in EXPECTED])

    def test_text_is_never_saved_as_formula(self):
        cell = sheet([{**EXPECTED[0], "Particulars": "=1+1"}])["B2"]
        self.assertEqual((cell.data_type, cell.value), ("s", "=1+1"))


if __name__ == "__main__":
    unittest.main()
