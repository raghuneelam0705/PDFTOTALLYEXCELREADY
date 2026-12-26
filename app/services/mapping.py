"""Cautious ledger suggestions from SBI-style narrations.

Only a few narrations say what the money was for. Everything else is left without a
ledger for the user to decide. `key` identifies the other party, so that one choice
can be reused for the same party; it is empty when the narration does not name one.
"""

from __future__ import annotations

import re

# (direction, pattern anchored at the start, voucher type, ledger, reason)
RULES = (
    ("debit", r"(DEBIT )?(ATM ?CARD (AMC|ANNUAL)|SMS (CHARGES|CHGS|CHG)\b|MIN(IMUM)? BAL(ANCE)? CH)",
     "Payment", "Bank Charges", "bank charges"),
    ("credit", r"(CREDIT )?INTEREST CREDIT\b", "Receipt", "Bank Interest", "bank interest"),
    ("debit", r"(WDL )?ATM (WDL|CASH)\b", "Contra", "Cash", "ATM cash"),
    ("credit", r"(DEP )?CASH DEPOSIT SELF\b", "Contra", "Cash", "own cash deposit"),
)


def _squash(text: str) -> str:
    """Drop spaces: the PDF wraps lines in the middle of names."""
    return re.sub(r"\s", "", text)


def _party_key(text: str) -> str:
    upi = re.search(r"\bUPI/(?:DR|CR)/\d+/(.+)", text)
    if upi:
        parts = upi.group(1).split("/")
        return "UPI|" + "|".join(_squash(p) for p in parts[:3]) if len(parts) > 3 else ""

    account = re.search(r"\bTRFR (?:FROM|TO) (\d{9,})\b", text)
    if account:
        return f"ACCOUNT|{account.group(1)}"

    neft = re.search(r"\bNEFT\*([A-Z]{4}0[A-Z0-9]{6})\*[^*]+\*(.+?)(?: \d{9,}|$)", text)
    if neft:
        return f"NEFT|{neft.group(1)}|{_squash(neft.group(2))}"

    cheque = re.search(r"\bSESS \d+ (.+?)(?: \d{6,}|$)", text)
    if cheque:
        return f"CHEQUE|{_squash(cheque.group(1))}"
    return ""


def suggest_mapping(particulars: str, is_debit: bool) -> dict[str, str]:
    text = " ".join(particulars.split()).upper()
    direction = "debit" if is_debit else "credit"

    for rule_direction, pattern, voucher_type, ledger, reason in RULES:
        if rule_direction == direction and re.match(pattern, text):
            return {
                "voucher_type": voucher_type,
                "ledger": ledger,
                "reason": reason,
                "key": f"RULE|{reason}",
            }

    party = _party_key(text)
    return {
        "voucher_type": "Payment" if is_debit else "Receipt",
        "ledger": "",
        "reason": "",
        "key": f"{direction}|{party}" if party else "",
    }
