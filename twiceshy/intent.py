"""Intent key: the identity of "this exact change, for this case". Built by code, never by a model."""
import hashlib
import json


def intent_key(*, shop_id: str, order_id: str, action_type: str, amount_minor: int | None,
               currency: str | None, case_id: str) -> str:
    return digest(*fields(shop_id=shop_id, order_id=order_id, action_type=action_type, amount_minor=amount_minor,
                          currency=currency, case_id=case_id))


def fields(*, shop_id, order_id, action_type, amount_minor, currency, case_id) -> tuple:
    """The parts of the key in their one written form. Kept apart from the hash because upper-casing follows
    Python's Unicode tables, and the Rust version of digest (rules.py) must not depend on tables of its own."""
    return (str(shop_id), str(order_id), str(action_type),
            None if amount_minor is None else int(amount_minor),
            None if currency is None else str(currency).upper(), str(case_id))


def digest(shop_id: str, order_id: str, action_type: str, amount_minor: int | None, currency: str | None,
           case_id: str) -> str:
    # JSON array encoding: fields cannot run into each other ("a|b","c" vs "a","b|c").
    material = json.dumps(["twiceshy-intent-v1", shop_id, order_id, action_type, amount_minor, currency, case_id],
                          separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
