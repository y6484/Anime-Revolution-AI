"""Narration quality checks for Mini Storm AI Studio."""
import re
import unicodedata


_PATTERNS = (
    re.compile(r"\ble garcon aux cheveux (?:noirs|blonds|blancs|roux|longs|courts)\b", re.I),
    re.compile(r"\bla fille aux cheveux (?:noirs|blonds|blancs|roux|longs|courts)\b", re.I),
    re.compile(r"\bl['’]homme masque\b", re.I),
    re.compile(r"\bl['’]homme aux cheveux\b", re.I),
    re.compile(r"\ble jeune homme\b", re.I),
    re.compile(r"\ble type\b", re.I),
)


def _fold(text):
    value = unicodedata.normalize("NFKD", str(text or "").lower())
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def find_appearance_labels(script):
    """Return vague appearance-based character labels that should be replaced by names."""
    text = _fold(unicodedata.normalize("NFKC", str(script or "")))
    found = []
    for pattern in _PATTERNS:
        for match in pattern.finditer(text):
            label = match.group(0)
            if label.casefold() not in {item.casefold() for item in found}:
                found.append(label)
    return found
