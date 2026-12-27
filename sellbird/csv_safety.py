"""Treat externally collected CSV fields as spreadsheet data, not formulas."""

import unicodedata


def safe_cell(value):
    """Preserve numeric and ordinary text values; neutralize formula-like text.

    CSV quoting alone does not stop formula evaluation in spreadsheet apps.
    Check compatibility-normalized leading characters too, while preserving
    the original text after the protective apostrophe. CSV is not a security
    boundary once edited or re-exported by other tools.
    """
    if isinstance(value, (int, float)):
        return value
    text = "" if value is None else str(value)
    normalized = unicodedata.normalize("NFKC", text)
    # Spreadsheet software may ignore whitespace and invisible format chars.
    probe = normalized
    while probe and (probe[0].isspace() or unicodedata.category(probe[0]) == "Cf"):
        probe = probe[1:]
    if normalized.startswith(("\t", "\r", "\n")) or probe.startswith(("=", "+", "-", "@", "|", "%")):
        return "'" + text
    return text
