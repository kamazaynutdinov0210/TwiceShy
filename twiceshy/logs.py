"""Structured, safe logs: `event key=value ...` lines carrying ids (case, action, job), never customer
text, never secrets. A redaction filter is a second line of defence for anything that slips in."""
import logging
import re
import sys

_SECRET = re.compile(r"(sk-ant-[\w-]+|sk-or-[\w-]+|[sr]k_(?:test|live)_\w+|Bearer\s+\S+|"
                     r"postgres(?:ql)?://[^:\s]+:[^@\s]+@)")


class _Redact(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        clean = _SECRET.sub("[redacted]", msg)
        if clean != msg:
            record.msg, record.args = clean, ()
        return True


def setup(name: str = "twiceshy") -> logging.Logger:
    root = logging.getLogger("twiceshy")
    if not root.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        h.addFilter(_Redact())
        root.addHandler(h)
        root.setLevel(logging.INFO)
        root.propagate = False
    return logging.getLogger(name)


def kv(event: str, **fields) -> str:
    parts = [event] + [f"{k}={v}" for k, v in fields.items() if v is not None]
    return " ".join(parts)


def redact(text: str) -> str:
    return _SECRET.sub("[redacted]", text)
