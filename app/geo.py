"""Heuristics: which country, work mode and remote scope does a posting describe?"""
from __future__ import annotations

import re

COUNTRY_ALIASES = {
    "germany": "DE", "deutschland": "DE", "united kingdom": "GB", "great britain": "GB",
    "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "ireland": "IE", "netherlands": "NL", "the netherlands": "NL", "holland": "NL",
    "france": "FR", "spain": "ES", "portugal": "PT", "italy": "IT", "poland": "PL",
    "sweden": "SE", "denmark": "DK", "finland": "FI", "norway": "NO", "austria": "AT",
    "belgium": "BE", "luxembourg": "LU", "czech republic": "CZ", "czechia": "CZ",
    "estonia": "EE", "latvia": "LV", "lithuania": "LT", "greece": "GR", "hungary": "HU",
    "romania": "RO", "bulgaria": "BG", "croatia": "HR", "slovenia": "SI", "slovakia": "SK",
    "cyprus": "CY", "malta": "MT", "switzerland": "CH", "australia": "AU",
    "new zealand": "NZ", "india": "IN", "united states": "US", "united states of america": "US",
    "canada": "CA", "singapore": "SG", "united arab emirates": "AE", "brazil": "BR",
    "mexico": "MX", "japan": "JP", "south africa": "ZA", "turkey": "TR", "ukraine": "UA",
    "serbia": "RS", "israel": "IL", "argentina": "AR", "colombia": "CO", "china": "CN",
    "europe": "EU", "european union": "EU", "emea": "EU",
    "latin america": "LATAM", "latam": "LATAM", "south america": "LATAM",
    "central america": "LATAM", "north america": "AMER", "americas": "AMER",
}

CITY_TO_COUNTRY = {
    # Germany
    "berlin": "DE", "munich": "DE", "münchen": "DE", "hamburg": "DE", "frankfurt": "DE",
    "cologne": "DE", "köln": "DE", "stuttgart": "DE", "düsseldorf": "DE", "dusseldorf": "DE",
    "leipzig": "DE", "dresden": "DE", "nuremberg": "DE", "nürnberg": "DE", "hannover": "DE",
    "karlsruhe": "DE", "bonn": "DE", "bremen": "DE", "potsdam": "DE", "mannheim": "DE",
    # Netherlands / Belgium / Lux
    "amsterdam": "NL", "rotterdam": "NL", "utrecht": "NL", "eindhoven": "NL", "the hague": "NL",
    "den haag": "NL", "delft": "NL", "groningen": "NL", "brussels": "BE", "antwerp": "BE",
    "ghent": "BE", "leuven": "BE", "luxembourg city": "LU",
    # Ireland / UK
    "dublin": "IE", "cork": "IE", "galway": "IE", "limerick": "IE",
    "london": "GB", "manchester": "GB", "edinburgh": "GB", "glasgow": "GB", "birmingham": "GB",
    "bristol": "GB", "leeds": "GB", "cambridge": "GB", "oxford": "GB", "belfast": "GB",
    "cardiff": "GB", "sheffield": "GB", "liverpool": "GB", "newcastle": "GB", "nottingham": "GB",
    # France / Iberia / Italy
    "paris": "FR", "lyon": "FR", "toulouse": "FR", "marseille": "FR", "nantes": "FR",
    "madrid": "ES", "barcelona": "ES", "valencia": "ES", "malaga": "ES", "seville": "ES",
    "lisbon": "PT", "lisboa": "PT", "porto": "PT", "braga": "PT",
    "milan": "IT", "rome": "IT", "turin": "IT", "bologna": "IT",
    # Nordics / Baltics
    "stockholm": "SE", "gothenburg": "SE", "malmö": "SE", "malmo": "SE", "copenhagen": "DK",
    "aarhus": "DK", "helsinki": "FI", "espoo": "FI", "tampere": "FI", "oslo": "NO",
    "tallinn": "EE", "tartu": "EE", "riga": "LV", "vilnius": "LT", "kaunas": "LT",
    # Central / Eastern Europe
    "vienna": "AT", "wien": "AT", "graz": "AT", "salzburg": "AT", "warsaw": "PL",
    "krakow": "PL", "kraków": "PL", "wroclaw": "PL", "wrocław": "PL", "gdansk": "PL",
    "poznan": "PL", "prague": "CZ", "brno": "CZ", "budapest": "HU", "bucharest": "RO",
    "cluj-napoca": "RO", "sofia": "BG", "zagreb": "HR", "ljubljana": "SI", "bratislava": "SK",
    "athens": "GR", "thessaloniki": "GR", "valletta": "MT", "nicosia": "CY", "limassol": "CY",
    # Switzerland (not a default target, but lets us recognise it)
    "zurich": "CH", "zürich": "CH", "geneva": "CH", "basel": "CH", "zug": "CH", "lausanne": "CH",
    # Australia / NZ
    "sydney": "AU", "melbourne": "AU", "brisbane": "AU", "perth": "AU", "adelaide": "AU",
    "canberra": "AU", "gold coast": "AU", "auckland": "NZ", "wellington": "NZ",
    "christchurch": "NZ", "hamilton nz": "NZ",
    # India
    "bangalore": "IN", "bengaluru": "IN", "mumbai": "IN", "delhi": "IN", "new delhi": "IN",
    "gurgaon": "IN", "gurugram": "IN", "noida": "IN", "hyderabad": "IN", "chennai": "IN",
    "pune": "IN", "kolkata": "IN", "ahmedabad": "IN", "jaipur": "IN", "kochi": "IN",
    "karnataka": "IN", "maharashtra": "IN", "telangana": "IN", "tamil nadu": "IN",
    "haryana": "IN", "uttar pradesh": "IN",
    # A few non-target places so they are recognised as "somewhere else"
    "new york": "US", "san francisco": "US", "seattle": "US", "austin": "US", "boston": "US",
    "los angeles": "US", "chicago": "US", "toronto": "CA", "vancouver": "CA", "dubai": "AE",
    "abu dhabi": "AE", "tel aviv": "IL", "tokyo": "JP", "são paulo": "BR", "sao paulo": "BR",
    "mexico city": "MX",
}

_NAME_OVERRIDES = {"GB": "United Kingdom", "US": "United States", "NL": "Netherlands", "AE": "UAE",
                   "EU": "Europe (EU-wide)", "LATAM": "Latin America", "AMER": "Americas", "CZ": "Czechia"}


def country_name(code: str) -> str:
    """Display name for an ISO code or region pseudo-code."""
    if code in _NAME_OVERRIDES:
        return _NAME_OVERRIDES[code]
    for alias, c in COUNTRY_ALIASES.items():
        if c == code:
            return alias.title()
    return code


_KEYS = sorted({*COUNTRY_ALIASES, *CITY_TO_COUNTRY}, key=len, reverse=True)
_BIG = re.compile(r"(?<![\w])(" + "|".join(re.escape(k) for k in _KEYS) + r")(?![\w])", re.I)
_CODES = re.compile(r"\b(UK|USA|US|EU|UAE)\b")  # case-sensitive on purpose
_CODE_MAP = {"UK": "GB", "USA": "US", "US": "US", "EU": "EU", "UAE": "AE"}


def infer_countries(text: str | None) -> list[str]:
    """Ordered, de-duplicated ISO codes mentioned in a location string."""
    if not text:
        return []
    hits: list[tuple[int, str]] = []
    for m in _BIG.finditer(text):
        key = m.group(1).lower()
        code = COUNTRY_ALIASES.get(key) or CITY_TO_COUNTRY.get(key)
        if code:
            hits.append((m.start(), code))
    for m in _CODES.finditer(text):
        hits.append((m.start(), _CODE_MAP[m.group(1)]))
    hits.sort(key=lambda t: t[0])
    out: list[str] = []
    for _, code in hits:
        if code not in out:
            out.append(code)
    return out


def infer_work_mode(location: str = "", title: str = "", description: str = "",
                    explicit: str | None = None) -> str:
    if explicit:
        e = explicit.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
        if e in ("remote", "fullyremote"):
            return "remote"
        if e == "hybrid":
            return "hybrid"
        if e in ("onsite", "inoffice", "office"):
            return "onsite"
    head = f"{location} {title}".lower()
    if re.search(r"\bhybrid\b", head):
        return "hybrid"
    if re.search(r"\bremote\b|work from home|\bwfh\b|\banywhere\b|\bworldwide\b", head):
        return "remote"
    d = (description or "")[:3000].lower()
    if re.search(r"fully remote|100% remote|remote[- ]first|remote[- ]only|work from anywhere|"
                 r"this is a remote|remote position|remote role", d):
        return "remote"
    if re.search(r"\bhybrid\b", d):
        return "hybrid"
    if re.search(r"on-?site|in[- ]office|office[- ]based", d):
        return "onsite"
    return "unknown"


_WORLDWIDE_LOC = re.compile(r"\b(worldwide|world[- ]wide|anywhere|global(?:ly)?|any (?:country|location)|"
                            r"all countries|apac|asia)\b", re.I)
_WORLDWIDE_DESC = re.compile(
    r"(?:work|working|hire|hiring|apply)\s+(?:from\s+)?(?:anywhere|worldwide|globally)|"
    r"remote\s*[-–(]?\s*(?:worldwide|global|anywhere)|"
    r"open to (?:candidates|applicants) (?:from )?(?:anywhere|worldwide|all countries)|"
    r"fully distributed|work from anywhere", re.I)
_RESTRICTED = re.compile(
    r"(?:must|need to|required to|have to)\s+(?:be\s+)?(?:located|based|reside|live|resident)\s+in|"
    r"(?:\bus\b|u\.s\.|usa|united states|\buk\b|canada|\beu\b|europe|latam)[- ](?:only|residents? only)|"
    r"right to work in the (?:us|uk|united states|eu)", re.I)


def infer_remote_scope(work_mode: str, location: str = "", description: str = "") -> str:
    """For remote jobs: is the role open worldwide, restricted, or unclear?"""
    if work_mode != "remote":
        return "n/a"
    if _WORLDWIDE_LOC.search(location or ""):
        return "worldwide"
    if infer_countries(location):
        return "restricted"
    d = (description or "")[:4000]
    if _RESTRICTED.search(d):
        return "restricted"
    if _WORLDWIDE_DESC.search(d):
        return "worldwide"
    return "unknown"


# ---- can someone living in India apply to this remote job? ---------------------------------
_PLACES = (r"(?:the\s+)?(?:us|u\.s\.?|usa|united states|uk|united kingdom|canada|eu|european union|europe|"
           r"latam|latin america|north america|americas|emea)")
_INDIA_OK = re.compile(r"\b(india|indian|bangalore|bengaluru|karnataka|hyderabad|pune|chennai|mumbai|delhi|"
                       r"apac|asia|ist\b|utc\s*\+\s*5:?30)", re.I)
_EXCLUDED = re.compile(
    rf"\b{_PLACES}[- ](?:based\s+)?(?:applicants|candidates|residents|citizens)\s+only\b|"
    rf"\(?\b{_PLACES}[- ]only\b\)?|"
    r"\b(?:must|need to|needs to|required to|have to|should)\s+(?:be\s+)?(?:located|based|reside|residing|living|live)"
    r"\s+(?:in|within)\b[^.\n]{0,80}|"
    rf"\b(?:authori[sz]ed|eligible|permitted|legally able|able)\s+to\s+work\s+in\s+{_PLACES}\b[^.\n]{{0,40}}|"
    rf"\bright\s+to\s+work\s+in\s+{_PLACES}\b|"
    r"\bmust\s+live\s+in\s+a\s+(?:us\s+)?state\b[^.\n]{0,40}|"
    r"\b(?:cannot|can't|unable to|do not|don't|are not able to|not able to)\s+(?:hire|employ|consider)\b[^.\n]{0,60}",
    re.I)
_DOUBTFUL = re.compile(
    r"\b(?:within|in|overlap(?:ping)?\s+with|aligned\s+(?:to|with)|during)\s+[^.\n]{0,25}?\b"
    r"(?:est|edt|pst|pdt|cst|cdt|et|pt|ct|eastern|pacific|central|cet|cest|gmt|bst|uk|us)\b\s*"
    r"(?:time\s*zones?|timezones?|hours|time)[^.\n]{0,25}|"
    r"\b(?:us|u\.s\.)[- ]based\s+employees\b[^.\n]{0,30}|\bcurrent\s+us\s+(?:perks|benefits)\b|\b401\s*\(?k\)?",
    re.I)


_TITLE_REGION = re.compile(r"\b(EMEA|EU|Europe|European|US|USA|U\.S\.|UK|Americas|North America|LATAM|"
                           r"Latin America|Canada|Germany|DACH|Nordics|Benelux|France|Spain|Brazil|Mexico)\b")


def india_eligibility(location: str, description: str, countries: str = "", title: str = "") -> tuple[str, str]:
    """For remote jobs: 'listed' (India named in the locations), 'excluded', 'doubtful' or 'open'.

    Postings often say 'Anywhere' in the location and 'US applicants only' in the text, so the
    text decides. The evidence is the matched snippet, shown to you as the reason."""
    if "IN" in (countries or "").split(","):
        return "listed", "India is in the posting's allowed locations"
    m = _TITLE_REGION.search(title or "")
    if m and not _INDIA_OK.search(title or ""):
        return "excluded", f"the job title names a region: {m.group(0)}"
    text = (description or "")[:8000]
    for m in _EXCLUDED.finditer(text):
        window = text[max(0, m.start() - 40):m.end() + 120]
        if not _INDIA_OK.search(window):
            return "excluded", " ".join(m.group(0).split())[:110]
    m = _DOUBTFUL.search(text)
    if m:
        return "doubtful", " ".join(m.group(0).split())[:110]
    return "open", ""
