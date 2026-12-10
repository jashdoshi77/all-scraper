"""City normalization: raw strings from source pages -> config city slugs."""
from __future__ import annotations

import re

ALIASES = {
    "mumbai": "mumbai", "bombay": "mumbai", "navi mumbai": "mumbai",
    "thane": "mumbai", "kalyan": "mumbai", "dombivli": "mumbai",
    "vasai": "mumbai", "vasai-virar": "mumbai", "virar": "mumbai",
    "mira road": "mumbai", "ulhasnagar": "mumbai",
    "bengaluru": "bengaluru", "bangalore": "bengaluru", "bangalore city": "bengaluru",
    "bengaluru city": "bengaluru", "whitefield": "bengaluru",
    "koramangala": "bengaluru", "indiranagar": "bengaluru",
    "delhi": "delhi-ncr", "new delhi": "delhi-ncr", "delhi ncr": "delhi-ncr",
    "ncr": "delhi-ncr", "gurgaon": "delhi-ncr", "gurugram": "delhi-ncr",
    "noida": "delhi-ncr", "greater noida": "delhi-ncr", "faridabad": "delhi-ncr",
    "ghaziabad": "delhi-ncr",
    "pune": "pune",
    "goa": "goa", "panaji": "goa", "panjim": "goa", "vagator": "goa",
    "anjuna": "goa", "calangute": "goa", "candolim": "goa", "morjim": "goa",
    "hyderabad": "hyderabad", "secunderabad": "hyderabad",
    # Chandigarh tricity (chandigarh is an emerging market)
    "chandigarh": "chandigarh", "mohali": "chandigarh", "zirakpur": "chandigarh",
    "panchkula": "chandigarh",
    "chennai": "chennai", "madras": "chennai",
    "kolkata": "kolkata", "calcutta": "kolkata",
    "ahmedabad": "ahmedabad",
}

# City tokens to hunt for inside a messy free-text address, longest first so the
# most specific match wins (e.g. "greater noida" before "noida", "new delhi"
# before "delhi"). Only tokens that unambiguously imply a config city.
_ADDRESS_TOKENS = sorted(ALIASES.keys(), key=len, reverse=True)

# The FULL universe of config city slugs (core 9 + emerging tier-2). Keep in sync
# with config.yaml (cities + emerging_cities) and the adapter city maps. This is
# what makes normalize_city safe to return None: a string it can't resolve to one
# of THESE is genuinely unknown, and callers' `or <fallback>` chains must fire.
CORE_SLUGS = {
    "mumbai", "pune", "bengaluru", "kolkata", "delhi-ncr",
    "goa", "hyderabad", "chennai", "ahmedabad",
}
EMERGING_SLUGS = {
    "jaipur", "chandigarh", "vadodara", "surat", "indore", "lucknow", "kanpur",
    "ludhiana", "kochi", "dehradun", "nagpur", "coimbatore", "bhubaneswar",
    "guwahati", "raipur", "nashik", "udaipur",
}
# Union with ALIASES targets so every alias destination counts as known too.
KNOWN_SLUGS = CORE_SLUGS | EMERGING_SLUGS | set(ALIASES.values())


def normalize_city(raw: str | None) -> str | None:
    """Raw city string -> a config slug, or None if it doesn't resolve to one of
    our tracked cities. Returning None (not a fabricated slug) is deliberate: it
    lets callers fall back to the authoritative queried metro / an address scan /
    'unknown' instead of minting a phantom city that has no District baseline and
    therefore turns every event in it into a false gap."""
    if not raw:
        return None
    key = re.sub(r"\s+", " ", str(raw).strip().lower())
    if key in ALIASES:
        return ALIASES[key]
    slug = key.replace(" ", "-")
    return slug if slug in KNOWN_SLUGS else None


def city_from_text(text: str | None) -> str | None:
    """Find a known city slug inside a free-text address string.

    Source pages (e.g. District's schema.org Place.address) often expose only a
    flat street address like "..., Sector 53, Gurugram, Haryana 122011, India"
    with no clean locality field. Scan it for a known city/alias token and
    return its config slug. Whole-word match so "goa" doesn't fire on "Goakhali"
    and "pune" doesn't fire on "Punecity". Longest token wins.
    """
    if not text:
        return None
    hay = re.sub(r"\s+", " ", str(text).strip().lower())
    for token in _ADDRESS_TOKENS:
        if re.search(r"\b" + re.escape(token) + r"\b", hay):
            return ALIASES[token]
    return None
