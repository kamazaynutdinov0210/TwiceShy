"""Checks on every message TwiceShy sends to a customer.

Model-written text reaches a customer only if it passes these checks; if it fails, the case goes to
a person instead. The checks are deliberately strict and simple. A false alarm costs a person a
minute; a phishing link sent from the shop's own address costs far more.

A reply may not contain links, email addresses, phone numbers, requests for passwords, codes or
card or bank details, or amounts in another currency. It may mention money only if a refund was
made, and then only that exact amount."""
import re

MAX_CHARS = 2000

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_LINK = re.compile(r"(?i)\b(?:https?://|www\.)\S+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}\b(?:/\S*)?")
# Nine or more digits, optionally split by spaces or dashes. Dates, times, amounts and order ids
# have fewer digits or are joined by '.', ',', ':' or '/', which the look-arounds exclude.
_PHONE = re.compile(r"(?<![\w.,:/-])\+?\d(?:[ -]?\d){8,}(?![\w.,:/-])")
_SECRET_ASK = re.compile(
    r"(?i)\b(?:password|passcode|pin|otp|one[- ]time\s+(?:password|code|pin)|tac\s+code|cvv|cvc|"
    r"security\s+code|card\s+(?:number|details)|bank\s+(?:details|login|account\s+(?:number|details))|"
    r"log\s*-?in\s+details)\b")
_LURE = re.compile(
    r"(?i)\b(?:verify|confirm|update|validate)\s+(?:your\s+)?(?:card|account|identity|payment\s+details|bank)\b"
    r"|\b(?:click|tap)\s+(?:here|the\s+link|on\s+the\s+link|below)\b")
_OTHER_CURRENCY = re.compile(
    r"(?i)[$€£¥]\s?\d|\b(?:USD|SGD|EUR|GBP|IDR|THB)\s?\d|\d\s?(?:USD|SGD|EUR|GBP|dollars?)\b")
_NUM = r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?"
_MYR = re.compile(rf"(?i)\b(?:RM|MYR)\s?{_NUM}|{_NUM}\s?(?:ringgit|MYR)\b")


def rm(minor: int) -> str:
    return f"RM {minor / 100:,.2f}"


def amounts_minor(text: str) -> list[int]:
    """Ringgit amounts written in the text, in sen: 'RM 32.00', 'RM32', 'MYR 1,234.50', '20 ringgit'."""
    found = []
    for m in _MYR.finditer(text):
        whole, frac = (m.group(1), m.group(2)) if m.group(1) is not None else (m.group(3), m.group(4))
        found.append(int(whole.replace(",", "")) * 100 + int((frac or "").ljust(2, "0")))
    return found


def check(body: str, *, refunded_minor: int | None) -> list[str]:
    """Problems with a reply, as plain sentences ('contains a link'). Empty means it may be sent.
    refunded_minor is the refund this reply is about, or None when no money moves."""
    problems = []
    if len(body) > MAX_CHARS:
        problems.append(f"is longer than {MAX_CHARS} characters")
    if _EMAIL.search(body):
        problems.append("contains an email address")
    if _LINK.search(_EMAIL.sub(" ", body)):
        problems.append("contains a link")
    if _PHONE.search(body):
        problems.append("contains a phone number")
    if _SECRET_ASK.search(body):
        problems.append("asks for a password, PIN, one-time code or card or bank details")
    if _LURE.search(body):
        problems.append("asks the customer to click a link or verify an account, card or identity")
    if _OTHER_CURRENCY.search(body):
        problems.append("mentions an amount in another currency")
    for amount in amounts_minor(body):
        if refunded_minor is None:
            problems.append(f"mentions an amount ({rm(amount)}) although no money moves in this case")
        elif amount != refunded_minor:
            problems.append(f"mentions {rm(amount)}, but the refund is {rm(refunded_minor)}")
    return list(dict.fromkeys(problems))
