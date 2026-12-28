"""Intent key: the identity of "this exact change, for this case". Built by code, never by a model."""
import hashlib
import json


def intent_key(*, shop_id: str, order_id: str, action_type: str, amount_minor: int | None,
               currency: str | None, case_id: str) -> str:
    # JSON array encoding: fields cannot run into each other ("a|b","c" vs "a","b|c").
    material = json.dumps(
        ["twiceshy-intent-v1", str(shop_id), str(order_id), str(action_type),
         None if amount_minor is None else int(amount_minor),
         None if currency is None else str(currency).upper(), str(case_id)],
        separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
