"""Inputs for the rule core, one JSON object per line ({"fn", "args"}), as rust-anything reads them.

Without RUST_ANYTHING_SEED: a fixed list with every state and status pair, the policy's boundaries and awkward
text. With it (rust-anything fuzz --generator): random cases from the ranges the app really uses."""
import json
import os
import random

ACTION = ["proposed", "awaiting_approval", "ready", "executing", "unknown", "awaiting_human", "succeeded", "failed",
          "rejected"]
CASE = ["new", "investigating", "reviewing", "awaiting_approval", "executing", "resolved", "needs_human", "rejected",
        "failed"]
ODD = ["", " ", "READY", "ready ", "réady", "no_such_state", "\u0000"]
TEXT = ["", "ORD-1001", "a|b", "a\",\"b", "back\\slash", "tab\tline\nret\rff\fbs\b", "\u0000\u001f\u007f\u0080", "/",
        "é ß İ ı ŉ ǰ ﬁ", "\u2028\u2029", "日本", "😀", "RM 1,000.00"]
CURRENCY = ["MYR", "myr", "MyR", "USD", "", "ß", "ﬁ", "ŉ", "ı", "İ", "é", "ǆ", "ა", "😀"]
PROBLEMS = [[], ["the investigator never read the shipment, but a refund needs it"], ["a", "b; c", "é😀"], [""]]


def policy(paid=12900, used=0, amount=2500, limit=5000, ok=True, sus=False, today=0, cap=20000, problems=(),
           order_currency="MYR", currency="MYR"):
    return ["policy_decision", order_currency, paid, used, amount, currency, limit, ok, sus, today, cap, list(problems)]


def fixed():
    for a in ACTION + ODD:
        for b in ACTION + ODD:
            yield ["action_step_allowed", a, b]
    for a in CASE + ODD:
        for b in CASE + ODD:
            for person in (False, True):
                yield ["case_step_allowed", a, b, person]
    for amount in (-1, 0, 1, 2499, 2500, 4999, 5000, 5001, 12899, 12900, 12901, 10**10):
        yield policy(amount=amount)
        yield policy(amount=amount, limit=10**11, cap=None)
        yield policy(amount=amount, used=12900 - 2500)
        yield policy(amount=amount, used=20000)             # more refunded than paid: refundable is 0, not negative
        yield policy(amount=amount, today=20000 - 2500)
    for ok in (True, False):
        for sus in (True, False):
            for problems in PROBLEMS:
                for today in (0, 17500, 17501):
                    yield policy(ok=ok, sus=sus, problems=problems, today=today)
    for c in CURRENCY + TEXT:
        yield policy(currency=c)
        yield policy(order_currency=c, amount=0, paid=0)    # every hard reason at once
        yield ["intent_digest", "shop-kedai-contoh", "ORD-1001", "refund", 2500, c, "c1"]
    for t in TEXT:
        yield ["intent_digest", t, "ORD-1001", "refund", 2500, "MYR", "c1"]
        yield ["intent_digest", "s", t, t, None, None, t]
    for n in (None, 0, -1, 1, 10**10, 2**53, 2**53 + 1, 2**63 - 1, -2**63):
        yield ["intent_digest", "s", "ORD-1001", "refund", n, "MYR", "c1"]


def randomised(rng, n=2000):
    money = lambda: rng.choice([rng.randint(-5, 60000), rng.randint(0, 10**10), 0, 5000, 20000])
    for _ in range(n):
        kind = rng.randrange(4)
        if kind == 0:
            yield policy(paid=money(), used=money(), amount=money(), limit=money(), ok=rng.random() < .7,
                         sus=rng.random() < .3, today=money(), cap=rng.choice([None, money()]),
                         problems=rng.choice(PROBLEMS), currency=rng.choice(["MYR", "MYR", "USD", "myr"]))
        elif kind == 1:
            chars = lambda: "".join(chr(rng.choice([rng.randrange(0, 0x250), rng.randrange(0x20, 0x7f),
                                                    rng.randrange(0xE000, 0x11000)])) for _ in range(rng.randrange(9)))
            yield ["intent_digest", chars(), chars(), rng.choice(["refund", "message"]), rng.choice([None, money()]),
                   rng.choice([None, "MYR", chars()]), chars()]
        elif kind == 2:
            yield ["action_step_allowed", rng.choice(ACTION + ODD), rng.choice(ACTION + ODD)]
        else:
            yield ["case_step_allowed", rng.choice(CASE + ODD), rng.choice(CASE + ODD), rng.random() < .5]


seed = os.environ.get("RUST_ANYTHING_SEED")
for fn, *args in (fixed() if seed is None else randomised(random.Random(seed))):
    print(json.dumps({"fn": fn, "args": args}))
