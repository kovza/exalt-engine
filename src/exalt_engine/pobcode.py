"""Encode and decode Path of Building share codes.

A PoB code is the build XML, zlib-compressed, then base64 with the URL-safe
alphabet ('-' and '_' instead of '+' and '/'). PoB's headless mode cannot do the
compression itself, so it happens here.
"""

from __future__ import annotations

import base64
import binascii
import re
import zlib

# Refuse to inflate anything that would expand beyond this (zip-bomb guard).
MAX_XML_BYTES = 8 * 1024 * 1024


class PobCodeError(ValueError):
    pass


def encode(xml: str) -> str:
    raw = zlib.compress(xml.encode("utf-8"), 9)
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode(code: str, strict: bool = False) -> str:
    """A PoB code's XML. strict: nothing may follow the build's data (a word pasted onto the code's end)."""
    cleaned = re.sub(r"\s+", "", code or "")
    if not cleaned:
        raise PobCodeError("empty PoB code")
    cleaned = cleaned.replace("+", "-").replace("/", "_")
    cleaned += "=" * (-len(cleaned) % 4)
    try:
        raw = base64.b64decode(cleaned, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PobCodeError(f"not valid base64: {exc}") from exc
    try:
        inflater = zlib.decompressobj()
        xml = inflater.decompress(raw, MAX_XML_BYTES)
        if inflater.unconsumed_tail:
            raise PobCodeError("decoded build is too large")
        if not inflater.eof:
            raise PobCodeError("code is truncated or incomplete")
        if strict and inflater.unused_data:
            raise PobCodeError("something follows the code")
    except zlib.error as exc:
        raise PobCodeError(f"not valid zlib data: {exc}") from exc
    return xml.decode("utf-8", errors="replace")
