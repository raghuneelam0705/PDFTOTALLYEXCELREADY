"""Ledger suggestions, with made-up narrations in the SBI layout."""

import unittest

from app.services import converter
from app.services.mapping import suggest_mapping
from tests.test_statements import BANK, CLOSING, CREDIT, DEBIT, EXPECTED, FORWARD, HEADER, SUMMARY
from tests.pdf_fixture import build_pdf


class RuleTests(unittest.TestCase):
    def test_reliable_narrations_get_a_ledger(self):
        for text, is_debit, voucher_type, ledger in [
            ("DEBIT ATMCard AMC 123456*7890", True, "Payment", "Bank Charges"),
            ("SMS CHARGES", True, "Payment", "Bank Charges"),
            ("INTEREST CREDIT", False, "Receipt", "Bank Interest"),
            ("ATM WDL SOMEWHERE", True, "Contra", "Cash"),
            ("CASH DEPOSIT SELF", False, "Contra", "Cash"),
        ]:
            with self.subTest(text=text):
                got = suggest_mapping(text, is_debit)
                self.assertEqual((got["voucher_type"], got["ledger"]), (voucher_type, ledger))

    def test_unclear_narrations_are_left_for_the_user(self):
        for text, is_debit in [
            ("REMT THRU CHQ RTGS UTR NO: X1", True),
            ("CAS CASH CHEQUE CASH WITHDRAWAL BY CHQ", True),
            ("CASH DEPOSIT", False),  # could be a customer paying in cash
            ("WDL TFR UPI/DR/1/SMS CHARGES/ABCD/x@y/Pay", True),
            ("INTEREST CREDIT", True),
        ]:
            with self.subTest(text=text):
                self.assertEqual(suggest_mapping(text, is_debit)["ledger"], "")

    def test_same_party_has_same_key_despite_references_and_wrapping(self):
        first = suggest_mapping("WDL TFR UPI/DR/111/RA VI K/ABCD/ravi99/Pay m 1", True)["key"]
        again = suggest_mapping("WDL TFR UPI/DR/222/RAV I K/ABCD/ravi99/Paym 2", True)["key"]
        other = suggest_mapping("WDL TFR UPI/DR/333/MEENA/ABCD/meena1/Pay 3", True)["key"]
        money_in = suggest_mapping("DEP TFR UPI/CR/444/RA VI K/ABCD/ravi99/Pay 4", False)["key"]
        self.assertEqual(first, again)
        self.assertEqual(len({first, other, money_in}), 3)

    def test_no_key_without_a_named_party(self):
        for text in ("REMT THRU CHQ NEFT UTR NO: Z9", "CREDIT Chq 123456 UBI PrBr 1", "WDL TFR UPI/DR/1/CUT"):
            with self.subTest(text=text):
                self.assertEqual(suggest_mapping(text, True)["key"], "")


class BankSelectionTests(unittest.TestCase):
    PDF = build_pdf(BANK, [HEADER, FORWARD, CREDIT, DEBIT, CLOSING], SUMMARY)

    def test_chosen_bank_is_used(self):
        records, parser = converter.parse_pdf_records(self.PDF, bank="sbi")
        self.assertEqual((records, parser.bank_code), (EXPECTED, "sbi"))

    def test_wrong_bank_is_explained(self):
        with self.assertRaisesRegex(ValueError, "not HDFC"):
            converter.parse_pdf_records(self.PDF, bank="hdfc")


if __name__ == "__main__":
    unittest.main()
