"""Small shared helpers."""

import re


def normalize_phone(raw, default_cc="91"):
    """Return a phone number with no spaces/separators, E.164-style.

    Examples:
        '+91 701 790 2093' -> '+917017902093'
        '7017902093'       -> '+917017902093'
        '(0821) 428-2970'  -> '+918214282970'
    """
    if not raw:
        return ""
    s = str(raw).strip()
    has_plus = "+" in s
    digits = re.sub(r"\D", "", s)  # keep digits only
    if not digits:
        return ""
    if has_plus:                                   # already international
        return "+" + digits
    if digits.startswith("00"):                    # 00 = international prefix
        return "+" + digits[2:]
    if len(digits) == 10:                          # bare local number
        return "+" + default_cc + digits
    if len(digits) == 11 and digits.startswith("0"):  # trunk-prefixed local
        return "+" + default_cc + digits[1:]
    if digits.startswith(default_cc):              # already has country code
        return "+" + digits
    return "+" + digits
