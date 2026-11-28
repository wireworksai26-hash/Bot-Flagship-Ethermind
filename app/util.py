from __future__ import annotations

import re
import secrets
import unicodedata

_ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile("[​-‏‪-‮⁦-⁩﻿]")
_WS_RE = re.compile(r"[ \t]+")


def new_public_id(prefix: str, length: int = 8) -> str:
    return f"{prefix}-" + "".join(secrets.choice(_ID_ALPHABET) for _ in range(length))


def format_idr(amount: int) -> str:
    sign = "-" if amount < 0 else ""
    return f"{sign}Rp{abs(int(amount)):,}".replace(",", ".")


def format_money(amount: int, currency: str) -> str:
    return format_idr(amount) if currency == "IDR" else f"{amount:,} Stars".replace(",", ".")


def is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def clean_text(value: str, *, multiline: bool = False) -> str:
    """Normalisasi Unicode, buang karakter kontrol dan zero-width, rapikan spasi."""
    text = unicodedata.normalize("NFKC", value)
    text = _ZERO_WIDTH_RE.sub("", text)
    text = _CONTROL_RE.sub("", text)
    if multiline:
        text = "\n".join(_WS_RE.sub(" ", line).strip() for line in text.replace("\r\n", "\n").split("\n"))
        while "\n\n\n" in text:
            text = text.replace("\n\n\n", "\n\n")
        return text.strip()
    return _WS_RE.sub(" ", text.replace("\n", " ").replace("\r", " ")).strip()


def redact(text: str, *secrets_to_hide: str) -> str:
    for s in secrets_to_hide:
        if s and len(s) >= 6:
            text = text.replace(s, "***")
    return text
