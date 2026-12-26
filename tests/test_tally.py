"""Tally XML tests with made-up data. These do not prove that TallyPrime accepts the file."""

import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal

from fastapi import HTTPException

from app.main import export_tally_xml
from app.services.tally import (
    Entry, TallyRequest, TallyRow, TallyValidationError, build_vouchers, is_balanced, vouchers_to_xml,
)


def row(**changes):
    values = dict(
        date="02-06-2025", narration="NEFT OUT", reference="R1", debit="2000.00",
        balance="-1000.00", voucher_type="Payment", ledger="Rent",
    )
    return TallyRow(**{**values, **changes})


def receipt(**changes):
    values = dict(
        date="03-06-2025", narration="UPI IN", reference="R2", debit="", credit="500.50",
        balance="-499.50", voucher_type="Receipt", ledger="Sales",
    )
    return row(**{**values, **changes})


def request(*rows, **changes):
    values = dict(bank_ledger="SBI Current", opening_balance="1000.00", confirmed=True)
    return TallyRequest(rows=list(rows) or [row(), receipt()], **{**values, **changes})


def entries(voucher):
    return [
        (e.findtext("LEDGERNAME"), e.findtext("ISDEEMEDPOSITIVE"), e.findtext("AMOUNT"))
        for e in voucher.findall("ALLLEDGERENTRIES.LIST")
    ]


def parse(payload):
    return ET.fromstring(vouchers_to_xml(build_vouchers(payload))).findall("BODY/DATA/TALLYMESSAGE/VOUCHER")


class XmlTests(unittest.TestCase):
    def test_envelope(self):
        root = ET.fromstring(vouchers_to_xml(build_vouchers(request())))
        self.assertEqual(
            [(n.tag, n.text) for n in root.find("HEADER")],
            [("VERSION", "1"), ("TALLYREQUEST", "Import"), ("TYPE", "Data"), ("ID", "Vouchers")],
        )
        self.assertIsNone(root.find(".//LEDGER"))  # no masters, so no ledger is created

    def test_payment_receipt_and_contra_directions(self):
        payment, incoming, contra = parse(
            request(row(), receipt(), row(
                date="04-06-2025", debit="100", balance="-599.50", voucher_type="Contra", ledger="Cash"))
        )
        self.assertEqual(entries(payment), [("Rent", "Yes", "-2000.00"), ("SBI Current", "No", "2000.00")])
        self.assertEqual(entries(incoming), [("SBI Current", "Yes", "-500.50"), ("Sales", "No", "500.50")])
        self.assertEqual(entries(contra), [("Cash", "Yes", "-100.00"), ("SBI Current", "No", "100.00")])
        self.assertEqual(payment.findtext("DATE"), "20250602")
        self.assertEqual(payment.findtext("VOUCHERTYPENAME"), "Payment")
        self.assertEqual(payment.findtext("NARRATION"), "NEFT OUT Ref: R1")

    def test_special_characters_are_escaped(self):
        text = 'A&B <Traders> "x" \u20b9\nline\x0btwo'
        data = vouchers_to_xml(build_vouchers(request(row(narration=text, ledger="R&D <1>", reference=""))))
        self.assertIn(b"A&amp;B &lt;Traders&gt;", data)
        self.assertIn(b"&#8377;", data)
        voucher = ET.fromstring(data).find("BODY/DATA/TALLYMESSAGE/VOUCHER")
        self.assertEqual(voucher.findtext("NARRATION"), 'A&B <Traders> "x" \u20b9 line two')
        self.assertEqual(entries(voucher)[0][0], "R&D <1>")

    def test_ids_are_stable_and_unique(self):
        ids = lambda *rows: [v.get("REMOTEID") for v in parse(request(*rows, accept_balance_mismatch=True))]
        first = ids(row(), receipt())
        self.assertEqual(first, ids(row(narration="edited", ledger="Other"), receipt()))
        self.assertEqual(len(set(ids(row(), row()))), 2)

    def test_skipped_rows_are_left_out(self):
        self.assertEqual(len(parse(request(row(include=False, voucher_type="", ledger=""), receipt()))), 1)

    def test_balance_check(self):
        self.assertTrue(is_balanced((Entry("a", True, Decimal("0.10")), Entry("b", False, Decimal("0.10")))))
        self.assertFalse(is_balanced((Entry("a", True, Decimal("0.10")), Entry("b", False, Decimal("0.11")))))


class InvalidInputTests(unittest.TestCase):
    def assert_error(self, payload, text):
        with self.assertRaises(TallyValidationError) as caught:
            build_vouchers(payload)
        self.assertIn(text, str(caught.exception))

    def test_invalid_mappings(self):
        cases = [
            (dict(voucher_type=""), "choose Payment or Contra"),
            (dict(voucher_type="Receipt"), "choose Payment or Contra"),
            (dict(ledger=" "), "choose a ledger"),
            (dict(ledger="sbi current"), "different from the bank ledger"),
        ]
        for changes, message in cases:
            with self.subTest(changes=changes):
                self.assert_error(request(row(**changes)), message)

    def test_ledger_list_bank_ledger_and_confirmation(self):
        self.assert_error(request(row(), ledger_names=["SBI Current", "Wages"]), "'Rent' is not in your ledger list")
        self.assert_error(request(row(), bank_ledger=""), "bank ledger")
        self.assert_error(request(row(), confirmed=False), "Confirm")

    def test_bad_values_are_not_adjusted(self):
        for changes, message in [
            (dict(debit="10.005"), "at most 2 decimals"),
            (dict(debit="-5"), "positive"),
            (dict(debit="0"), "positive"),
            (dict(credit="1.00"), "not both"),
            (dict(date="2025-06-02"), "DD-MM-YYYY"),
        ]:
            with self.subTest(changes=changes):
                self.assert_error(request(row(**changes), accept_balance_mismatch=True), message)

    def test_edited_amount_needs_acknowledgement(self):
        edited = row(debit="2001.00")
        self.assert_error(request(edited), "statement shows")
        self.assertEqual(len(parse(request(edited, accept_balance_mismatch=True))), 1)

    def test_endpoint(self):
        response = export_tally_xml(request(file_name='June "July".pdf'))
        self.assertEqual(response.headers["x-voucher-count"], "2")
        self.assertIn('filename="June _July_-tally.xml"', response.headers["content-disposition"])
        with self.assertRaises(HTTPException) as caught:
            export_tally_xml(request(confirmed=False))
        self.assertEqual(caught.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
