"""PyMuPDF notice parser with unreadable/scanned detection and multi-post splitting."""

from __future__ import annotations

from dataclasses import dataclass, field
import re

import pymupdf

from isro_radar.normalize import (
    clean_whitespace,
    extract_ad_number,
    normalize_post_code,
    parse_indian_date,
    stable_hash,
)


@dataclass
class ParsedPostSection:
    post_code_raw: str | None
    post_code_norm: str | None
    heading: str
    text: str
    role_summary: str | None = None
    discipline: str | None = None
    vacancies: int | None = None
    qualification_text: str | None = None
    experience_text: str | None = None
    gate_route: str | None = None
    gate_detail: str | None = None
    min_cgpa_or_pct: str | None = None
    cutoff_date_text: str | None = None
    opening_date: str | None = None
    closing_date: str | None = None


@dataclass
class ParsedPdfResult:
    ok: bool
    unreadable: bool = False
    unreadable_reason: str | None = None
    page_count: int = 0
    full_text: str = ""
    text_hash: str | None = None
    ad_number_raw: str | None = None
    opening_date: str | None = None
    closing_date: str | None = None
    extended_closing_date: str | None = None
    is_cancelled: bool = False
    sections: list[ParsedPostSection] = field(default_factory=list)


_POST_SPLIT_RE = re.compile(
    r"(?im)^[ \t]*(?:post\s*code|post\s*no\.?|pc)\s*[:\-–—#]?\s*([A-Z]?\d{1,3}[A-Z]?)\b([^\n]{0,180})"
)

_EXTENDED_DATE_RE = re.compile(
    r"(?:extended|extension|revised\s+last\s+date|revised\s+closing\s+date|last\s+date.{0,45}extended)"
    r".{0,60}?(?:up\s*to|till|until|to|is|on)\s*[:\-]?\s*"
    r"(\d{1,2}[./\-]\d{1,2}[./\-]20\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s*20\d{2})",
    re.I | re.S,
)

_OPENING_DATE_RE = re.compile(
    r"(?:opening\s+date|commencement\s+of\s+online|starts?\s+from|online\s+registration\s+from|from)\s*[:\-]?\s*"
    r"(\d{1,2}[./\-]\d{1,2}[./\-]20\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s*20\d{2})",
    re.I,
)

_CLOSING_DATE_RE = re.compile(
    r"(?:last\s+date(?:\s+for\s+(?:submission|receipt|online\s+application)[^:\n]{0,40})?|closing\s+date|apply\s+(?:by|before|up\s*to))\s*[:\-]?\s*"
    r"(\d{1,2}[./\-]\d{1,2}[./\-]20\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s*20\d{2})",
    re.I,
)

_VACANCY_RE = re.compile(
    r"(?:(?:no\.?\s*of\s*)?vacanc(?:y|ies)|number\s+of\s+posts?|total\s+posts?)\s*[:\-]?\s*(\d{1,3})\b",
    re.I,
)

_CANCEL_RE = re.compile(
    r"\b(?:recruitment\s+process.{0,40}cancelled|stands?\s+cancelled|hereby\s+cancelled|notice\s+for\s+cancellation|withdrawn)\b",
    re.I,
)

_CGPA_RE = re.compile(
    r"(?:minimum\s+(?:of\s+)?|at\s*least\s+|not\s+less\s+than\s+)?(\d{1,2}(?:\.\d{1,2})?\s*%(?:\s*marks)?|\d\.\d{1,2}\s*(?:/\s*10)?\s*cgpa|cgpa\s*(?:of\s*)?\d\.\d{1,2})",
    re.I,
)

_CUTOFF_RE = re.compile(
    r"([^\n.]*(?:as\s+on\s+the\s+closing\s+date|on\s+or\s+before\s+the\s+last\s+date|final\s+result|final\s+year|result\s+awaited|appearing\s+candidates|qualification.{0,40}before|cutoff|cut-off)[^\n.]*)",
    re.I,
)

_QUAL_RE = re.compile(
    r"(?:essential\s+)?qualifications?\s*[:\-]?\s*([^\n]{10,450})",
    re.I,
)

_EXP_RE = re.compile(
    r"(?:essential\s+)?experience\s*[:\-]?\s*([^\n]{5,300})",
    re.I,
)


def parse_pdf_bytes(pdf_bytes: bytes, *, max_pages: int = 40) -> ParsedPdfResult:
    """Extract normalized text and per-post sections from PDF bytes using PyMuPDF."""
    if not pdf_bytes or not pdf_bytes.lstrip().startswith(b"%PDF"):
        return ParsedPdfResult(
            ok=False,
            unreadable=True,
            unreadable_reason="Downloaded content is empty or not a valid PDF header",
        )
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        return ParsedPdfResult(
            ok=False,
            unreadable=True,
            unreadable_reason=f"PDF could not be opened by PyMuPDF ({type(exc).__name__})",
        )

    try:
        if doc.is_encrypted:
            return ParsedPdfResult(
                ok=False,
                unreadable=True,
                unreadable_reason="PDF is encrypted/password-protected",
                page_count=doc.page_count,
            )
        page_count = doc.page_count
        if page_count == 0:
            return ParsedPdfResult(
                ok=False,
                unreadable=True,
                unreadable_reason="PDF has zero pages",
                page_count=0,
            )

        texts: list[str] = []
        pages_to_read = min(page_count, max_pages)
        for idx in range(pages_to_read):
            texts.append(doc[idx].get_text("text") or "")
        raw_text = "\n".join(texts)
    except Exception as exc:
        return ParsedPdfResult(
            ok=False,
            unreadable=True,
            unreadable_reason=f"PDF text extraction failed ({type(exc).__name__})",
        )
    finally:
        doc.close()

    normalized_for_hash = clean_whitespace(raw_text).lower()
    char_count = len(normalized_for_hash)
    chars_per_page = char_count / max(1, min(page_count, max_pages))
    if char_count < 60 or (page_count >= 1 and chars_per_page < 30):
        return ParsedPdfResult(
            ok=True,
            unreadable=True,
            unreadable_reason=(
                f"PDF appears scanned/image-only or nearly empty ({char_count} chars across {page_count} page(s))"
            ),
            page_count=page_count,
            full_text=raw_text.strip(),
            text_hash=stable_hash(normalized_for_hash) if normalized_for_hash else None,
        )

    ad_number_raw = extract_ad_number(raw_text[:4000])
    ext_m = _EXTENDED_DATE_RE.search(raw_text)
    extended_closing = parse_indian_date(ext_m.group(1)) if ext_m else None

    open_m = _OPENING_DATE_RE.search(raw_text)
    opening_date = parse_indian_date(open_m.group(1)) if open_m else None

    close_m = _CLOSING_DATE_RE.search(raw_text)
    closing_date = parse_indian_date(close_m.group(1)) if close_m else None
    if extended_closing:
        closing_date = extended_closing

    is_cancelled = bool(_CANCEL_RE.search(raw_text[:5000]))
    sections = _split_post_sections(raw_text, default_open=opening_date, default_close=closing_date)

    return ParsedPdfResult(
        ok=True,
        unreadable=False,
        page_count=page_count,
        full_text=raw_text.strip(),
        text_hash=stable_hash(normalized_for_hash),
        ad_number_raw=ad_number_raw,
        opening_date=opening_date,
        closing_date=closing_date,
        extended_closing_date=extended_closing,
        is_cancelled=is_cancelled,
        sections=sections,
    )


def _split_post_sections(
    text: str,
    *,
    default_open: str | None,
    default_close: str | None,
) -> list[ParsedPostSection]:
    """Split a mixed recruitment PDF into per-post-code sections without dropping ECE entries."""
    matches = list(_POST_SPLIT_RE.finditer(text))
    if not matches:
        return []

    # Filter out duplicate consecutive references inside narrative text by keeping blocks of >= 40 chars
    # or where the heading contains a plausible post description.
    sections: list[ParsedPostSection] = []
    seen_codes: set[str] = set()
    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else min(len(text), start + 3500)
        block = text[start:end].strip()
        if len(block) < 35:
            continue
        raw_code = match.group(1).strip()
        norm_code = normalize_post_code(raw_code)
        if not norm_code or norm_code in seen_codes:
            # Allow merge only if previous section for same code is tiny; keep simple & conservative.
            continue
        # Guard against generic prose mentions like "Post Code 02 mentioned above"
        if re.search(r"mentioned\s+above|vide\s+above|refer\s+para", match.group(2), re.I):
            continue
        seen_codes.add(norm_code)
        heading = clean_whitespace(f"Post Code {raw_code} {match.group(2)}")[:180]
        sec = _extract_section_fields(
            raw_code=raw_code,
            norm_code=norm_code,
            heading=heading,
            block=block,
            default_open=default_open,
            default_close=default_close,
        )
        sections.append(sec)
    return sections


def _extract_section_fields(
    *,
    raw_code: str,
    norm_code: str,
    heading: str,
    block: str,
    default_open: str | None,
    default_close: str | None,
) -> ParsedPostSection:
    flat = clean_whitespace(block)
    vac_m = _VACANCY_RE.search(flat)
    vacancies = int(vac_m.group(1)) if vac_m else None

    qual_m = _QUAL_RE.search(block)
    qualification_text = clean_whitespace(qual_m.group(1)) if qual_m else None

    exp_m = _EXP_RE.search(block)
    experience_text = clean_whitespace(exp_m.group(1)) if exp_m else None

    cgpa_m = _CGPA_RE.search(flat)
    min_cgpa_or_pct = clean_whitespace(cgpa_m.group(1)) if cgpa_m else None

    cut_m = _CUTOFF_RE.search(block)
    cutoff_date_text = clean_whitespace(cut_m.group(1))[:260] if cut_m else None

    gate_route, gate_detail = extract_gate_info(flat)

    role_summary = _guess_role_summary(heading, flat)
    discipline = _guess_discipline(heading, qualification_text or flat)

    open_m = _OPENING_DATE_RE.search(block)
    close_m = _CLOSING_DATE_RE.search(block)
    ext_m = _EXTENDED_DATE_RE.search(block)

    opening = parse_indian_date(open_m.group(1)) if open_m else default_open
    closing = (
        parse_indian_date(ext_m.group(1))
        if ext_m
        else (parse_indian_date(close_m.group(1)) if close_m else default_close)
    )

    return ParsedPostSection(
        post_code_raw=raw_code,
        post_code_norm=norm_code,
        heading=heading,
        text=flat[:3000],
        role_summary=role_summary,
        discipline=discipline,
        vacancies=vacancies,
        qualification_text=qualification_text,
        experience_text=experience_text,
        gate_route=gate_route,
        gate_detail=gate_detail,
        min_cgpa_or_pct=min_cgpa_or_pct,
        cutoff_date_text=cutoff_date_text,
        opening_date=opening,
        closing_date=closing,
    )


def extract_gate_info(text: str) -> tuple[str | None, str | None]:
    """Extract explicit GATE vs written-test route without inventing missing details."""
    if not text:
        return None, None
    has_gate = bool(re.search(r"\bGATE\b", text))
    has_written = bool(re.search(r"\b(?:written\s+test|computer\s+based\s+test|\bCBT\b)\b", text, re.I))

    if has_gate:
        # Capture sentence containing GATE
        sent = re.search(r"([^.\n]{0,120}\bGATE\b[^.\n]{0,180})", text)
        detail = clean_whitespace(sent.group(1)) if sent else "GATE mentioned (details unclear)"
        if has_written:
            return "both", detail
        return "gate", detail

    if has_written:
        return "written_test", "Written test / CBT route (no GATE requirement stated)"
    return None, None


def _guess_role_summary(heading: str, flat: str) -> str | None:
    sample = f"{heading} {flat[:240]}"
    for pat, label in (
        (r"scientist\s*/\s*engineer\s*['‘\"]?s[cd]['’\"]?", None),
        (r"graduate\s+apprentice", "Graduate Apprentice"),
        (r"technician\s+apprentice", "Technician Apprentice"),
        (r"trade\s+apprentice", "Trade Apprentice"),
        (r"technical\s+assistant", "Technical Assistant"),
        (r"scientific\s+assistant", "Scientific Assistant"),
        (r"project\s+scientist[- ]?i\b", "Project Scientist-I"),
        (r"project\s+associate[- ]?i\b", "Project Associate-I"),
        (r"junior\s+research\s+fellow|\bJRF\b", "Junior Research Fellow (JRF)"),
        (r"research\s+associate", "Research Associate"),
        (r"technician\s*['‘\"]?b['’\"]?", "Technician 'B'"),
        (r"draughtsman\s*['‘\"]?b['’\"]?", "Draughtsman 'B'"),
    ):
        m = re.search(pat, sample, re.I)
        if m:
            return label or clean_whitespace(m.group(0))
    return heading[:100] if heading else None


def _guess_discipline(heading: str, text: str) -> str | None:
    sample = f"{heading} {text[:350]}"
    for pat, label in (
        (r"electronics\s*(?:&|and)\s*communication|\bece\b", "Electronics & Communication"),
        (r"electronics\s*(?:&|and)\s*telecommunication|\be&tc\b", "Electronics & Telecommunication"),
        (r"electrical\s*(?:&|and)\s*electronics|\beee\b", "Electrical & Electronics"),
        (r"electronics\s*(?:&|and)\s*instrumentation", "Electronics & Instrumentation"),
        (r"\belectronics\b", "Electronics"),
        (r"\bmechanical\b", "Mechanical"),
        (r"\bcivil\b", "Civil"),
        (r"computer\s+science|\bcse\b", "Computer Science"),
        (r"\bchemical\b", "Chemical"),
        (r"\belectrical\b", "Electrical"),
        (r"\bmetallurg", "Metallurgy"),
        (r"\baerospace\b", "Aerospace"),
        (r"\bagriculture\b", "Agriculture"),
        (r"atmospheric\s+science", "Atmospheric Sciences"),
        (r"physical\s+oceanography", "Physical Oceanography"),
        (r"\bphysics\b", "Physics"),
    ):
        if re.search(pat, sample, re.I):
            return label
    return None
