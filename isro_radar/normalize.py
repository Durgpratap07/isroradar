"""Normalization helpers for ISRO/SAC ad numbers, post codes, dates, bodies, and IDs."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import re
from urllib.parse import quote, urlsplit, urlunsplit

try:
    from zoneinfo import ZoneInfo

    IST = ZoneInfo("Asia/Kolkata")
except Exception:  # pragma: no cover - fallback when tzdata is absent on minimal Windows Python
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")  # type: ignore[assignment]


_CENTRE_PREFIX_MAP: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"\b(?:ISRO\s*[:/\-]\s*)?ICRB\b", re.I), "ICRB", "ISRO ICRB (Centralised Recruitment)"),
    # Check NE-SAC BEFORE SAC because hyphen creates a word boundary before 'SAC' in 'NE-SAC'!
    (re.compile(r"\bNE-?SAC\b|north\s+eastern\s+space", re.I), "NESAC", "NE-SAC Umiam"),
    (re.compile(r"\bSAC\b|space\s+applications\s+centre", re.I), "SAC", "SAC Ahmedabad"),
    (re.compile(r"\bVSSC\b|vikram\s+sarabhai", re.I), "VSSC", "VSSC Thiruvananthapuram"),
    (re.compile(r"\b(?:URSC|ISAC)\b|u\.?\s*r\.?\s*rao\s+satellite", re.I), "URSC", "URSC Bengaluru"),
    (re.compile(r"\bLPSC\b|liquid\s+propulsion", re.I), "LPSC", "LPSC Valiamala/Bengaluru"),
    (re.compile(r"\bSDSC(?:\s*SHAR)?\b|satish\s+dhawan", re.I), "SDSC SHAR", "SDSC SHAR Sriharikota"),
    (re.compile(r"\bNRSC\b|national\s+remote\s+sensing", re.I), "NRSC", "NRSC Hyderabad"),
    (re.compile(r"\bISTRAC\b", re.I), "ISTRAC", "ISTRAC Bengaluru"),
    (re.compile(r"\bIPRC\b|propulsion\s+complex", re.I), "IPRC", "IPRC Mahendragiri"),
    (re.compile(r"\bHSFC\b|human\s+space\s+flight", re.I), "HSFC", "HSFC Bengaluru"),
    (re.compile(r"\bMCF\b|master\s+control\s+facility", re.I), "MCF", "MCF Hassan/Bhopal"),
    (re.compile(r"\bIISU\b|inertial\s+systems\s+unit", re.I), "IISU", "IISU Thiruvananthapuram"),
    (re.compile(r"\bDECU\b|educational\s+communication", re.I), "DECU", "DECU Ahmedabad"),
    (re.compile(r"\bIIRS\b", re.I), "IIRS", "IIRS Dehradun"),
    (re.compile(r"\bIIST\b", re.I), "IIST", "IIST Thiruvananthapuram"),
    (re.compile(r"\bNARL\b", re.I), "NARL", "NARL Gadanki"),
    (re.compile(r"\bPRL\b", re.I), "PRL", "PRL Ahmedabad"),
    (re.compile(r"\bIN-?SPACe\b", re.I), "IN-SPACe", "IN-SPACe"),
    (re.compile(r"\bNSIL\b", re.I), "NSIL", "NSIL"),
    (re.compile(r"\bANTRIX\b", re.I), "ANTRIX", "ANTRIX"),
    (re.compile(r"\bISRO\s*HQ\b|headquarters", re.I), "ISRO HQ", "ISRO Headquarters"),
    (re.compile(r"\bDOS\b|department\s+of\s+space", re.I), "DOS", "Department of Space"),
]

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_ADVT_RE = re.compile(
    r"(?:advt\.?|advertisement)\s*(?:no\.?|number)?\s*[:\-]?\s*"
    r"([A-Za-z][A-Za-z0-9\s:/\-–—().]*?\b20\d{2}\b(?:\s*\([^)]+\))?)",
    re.I,
)

_POST_CODE_LIST_RE = re.compile(
    r"(?:post\s*codes?|pc)\s*[:\-–—]?\s*"
    r"(\d{1,3}(?:\s*(?:[-–—to]+|,|&|and)\s*\d{1,3})*)",
    re.I,
)

_SINGLE_PC_RE = re.compile(
    r"\b(?:post\s*code|pc)\s*[:\-–—#]?\s*([A-Z]?\d{1,3}[A-Z]?)\b",
    re.I,
)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    value = dt or now_utc()
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def today_ist(now: datetime | None = None) -> date:
    value = now or now_utc()
    return value.astimezone(IST).date()


def clean_whitespace(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.replace("\xa0", " ").replace("\u200d", "")).strip()


def normalize_url(url: str) -> str:
    """Percent-encode spaces/unsafe path chars (common on sac.gov.in PDFs) without double-encoding."""
    raw = clean_whitespace(url)
    parts = urlsplit(raw)
    path = quote(parts.path, safe="/:%@!$&'()*+,;=-._~")
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def extract_ad_number(text: str | None) -> str | None:
    if not text:
        return None
    cleaned = clean_whitespace(text)
    m = _ADVT_RE.search(cleaned)
    if m:
        candidate = m.group(1)
    else:
        # Fallback for bare patterns like SAC:01:2026, VSSC-334, SDSC SHAR/RMT/02/2026, ISRO:ICRB:03(EMC):2026
        bare = re.search(
            r"\b((?:ISRO\s*[:/]\s*)?(?:ICRB|SAC|VSSC|URSC|ISAC|LPSC|SDSC[\s\-]*SHAR|NRSC|ISTRAC|IPRC|HSFC|MCF|IISU|DECU|NE-?SAC|IIRS|IIST|NARL|PRL)"
            r"\s*[:/\-–—]\s*[A-Za-z0-9()/\-–—:\s]{1,28}?\b(?:20\d{2}|\d{3})\b)",
            cleaned,
            re.I,
        )
        if not bare:
            return None
        candidate = bare.group(1)
    # Trim trailing "dated ..." or punctuation
    candidate = re.split(r"\bd(?:ated|t\.?)\b", candidate, maxsplit=1, flags=re.I)[0]
    candidate = candidate.strip(" .,:;-–—")
    return candidate or None


def normalize_ad_number(ad_number: str | None) -> str | None:
    """Normalize equivalent ad formats (SAC:01:2026 == SAC/01/2026 == Advt. No. SAC: 01 :2026 dated ...)."""
    if not ad_number:
        return None
    s = clean_whitespace(ad_number)
    s = re.sub(r"^(?:advt\.?|advertisement)\s*(?:no\.?|number)?\s*[:\-]?\s*", "", s, flags=re.I)
    s = re.split(r"\bd(?:ated|t\.?)\b", s, maxsplit=1, flags=re.I)[0]
    # Normalize unicode dashes
    s = s.replace("–", "-").replace("—", "-").replace("−", "-")
    # Strip spaces around separators and normalize slashes/underscores/colons to ':'
    s = re.sub(r"\s*[:/\\]\s*", ":", s)
    s = re.sub(r"\s*-\s*", "-", s)
    s = re.sub(r"\s+", " ", s).strip(" .,:;-")
    s = s.upper()
    # Unify SAC:01:2026 and SAC-01-2026 and SDSC SHAR/RMT/02/2026 and SDSC-SHAR-RMT-2026-02
    s = s.replace("SDSC SHAR", "SDSC-SHAR")
    # Convert hyphen between alphanumeric segments to ':' except inside known compound tokens like IN-SPACE, NE-SAC, SDSC-SHAR, A-JPA, EMC-CEPO
    s = re.sub(r"(?<!IN)(?<!NE)(?<!SDSC)(?<!A)(?<!EMC)-(?!SPACE)(?!SAC)(?!SHAR)(?!JPA)(?!CEPO)", ":", s)
    s = re.sub(r":+", ":", s)
    s = re.sub(r"([A-Z]):(\d):", lambda m: f"{m.group(1)}:{m.group(2).zfill(2)}:", s)
    s = s.replace("_", ":")
    s = re.sub(r":+", ":", s)
    # Remove spaces before parentheses like '03 (EMC)' -> '03(EMC)'
    s = re.sub(r"\s+\(", "(", s)
    return s or None


def normalize_post_code(post_code: str | None) -> str | None:
    if not post_code:
        return None
    s = clean_whitespace(post_code).upper()
    s = re.sub(r"^(?:POST\s*CODE|POST\s*NO\.?|PC|CODE)\s*[:\-–—#]?\s*", "", s, flags=re.I)
    s = s.replace("–", "-").replace("—", "-").strip(" .,:;-")
    if not s:
        return None
    if re.fullmatch(r"\d{1,3}", s):
        return f"PC-{int(s):02d}"
    m = re.fullmatch(r"([A-Z]{1,3})[\-\s]?(\d{1,3})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return f"PC-{re.sub(r'[^A-Z0-9]+', '-', s).strip('-')}"


def extract_post_codes(text: str | None) -> list[str]:
    """Extract normalized single post codes, ranges (04-06), or lists (09, 10 & 11)."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    cleaned = clean_whitespace(text)
    for m in _POST_CODE_LIST_RE.finditer(cleaned):
        spec = m.group(1)
        # Ranges like 04-11
        for part in re.split(r",|&|\band\b", spec, flags=re.I):
            part = part.strip()
            rng = re.fullmatch(r"(\d{1,3})\s*(?:[-–—]|to)\s*(\d{1,3})", part, re.I)
            if rng:
                lo, hi = int(rng.group(1)), int(rng.group(2))
                if 0 < lo <= hi and (hi - lo) <= 30:
                    for n in range(lo, hi + 1):
                        code = f"PC-{n:02d}"
                        if code not in seen:
                            seen.add(code)
                            found.append(code)
                continue
            code = normalize_post_code(part)
            if code and code not in seen:
                seen.add(code)
                found.append(code)
    if not found:
        m = _SINGLE_PC_RE.search(cleaned)
        if m:
            code = normalize_post_code(m.group(1))
            if code:
                found.append(code)
    return found


def normalize_issuing_body(text: str | None, fallback_body: str = "ISRO") -> tuple[str, str]:
    """Return (canonical_code, display_name). Prioritize explicit ad prefix when unambiguous."""
    sample = clean_whitespace(text)
    if sample:
        for pat, code, display in _CENTRE_PREFIX_MAP:
            if pat.search(sample):
                return code, display
    for pat, code, display in _CENTRE_PREFIX_MAP:
        if pat.search(fallback_body):
            return code, display
    return fallback_body.upper().strip() or "ISRO", fallback_body.strip() or "ISRO"


def parse_indian_date(text: str | None) -> str | None:
    """Parse ISRO/SAC date formats into ISO YYYY-MM-DD, returning None if unparseable."""
    if not text:
        return None
    s = clean_whitespace(text)
    if not s or s.lower() in {"na", "n/a", "-", "--", "nil", "tba", "tbd"}:
        return None

    # ISO YYYY-MM-DD
    m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", s)
    if m:
        return _safe_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # DD.MM.YYYY, DD/MM/YYYY, DD-MM-YYYY
    m = re.search(r"\b(\d{1,2})[./\-](\d{1,2})[./\-](20\d{2})\b", s)
    if m:
        return _safe_iso(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    # Month DD, YYYY (including "Jan 23,2026" and "Sept 10,2026")
    m = re.search(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(20\d{2})\b", s, re.I)
    if m:
        month = _MONTHS.get(m.group(1).lower())
        if month:
            return _safe_iso(int(m.group(3)), month, int(m.group(2)))

    # DD Month YYYY (e.g., "12 June 2027", "19 June 2027")
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(20\d{2})\b", s, re.I)
    if m:
        month = _MONTHS.get(m.group(2).lower())
        if month:
            return _safe_iso(int(m.group(3)), month, int(m.group(1)))

    return None


def _safe_iso(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def format_date_human(iso_date: str | None) -> str:
    if not iso_date:
        return "Not specified"
    try:
        d = date.fromisoformat(iso_date)
        return d.strftime("%d %B %Y").lstrip("0")
    except ValueError:
        return iso_date


def stable_hash(value: str, length: int = 16) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def make_canonical_id(
    issuing_body: str,
    ad_number_norm: str | None,
    post_code_norm: str | None,
    fallback_url: str | None = None,
    fallback_title: str | None = None,
) -> str:
    """Build conservative canonical post ID: body|ad|post_code, body|ad|ADVT, or body|NOAD|hash."""
    body = issuing_body.upper().strip() or "ISRO"
    if ad_number_norm and post_code_norm:
        return f"{body}|{ad_number_norm}|{post_code_norm}"
    if ad_number_norm:
        return f"{body}|{ad_number_norm}|ADVT"
    # Missing IDs: handle conservatively using normalized URL path or normalized title slug hash
    if fallback_url:
        parts = urlsplit(fallback_url)
        key = f"{parts.netloc.lower()}{parts.path.rstrip('/').lower()}"
        return f"{body}|NOAD|{stable_hash(key, 12)}"
    slug = re.sub(r"[^a-z0-9]+", " ", (fallback_title or "").lower()).strip()
    return f"{body}|NOAD|{stable_hash(slug or 'unknown', 12)}"
