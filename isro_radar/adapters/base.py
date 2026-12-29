"""Base adapter interface and shared ISRO detail-page / PDF helper functions."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from isro_radar.http_client import Fetcher
from isro_radar.models import (
    PHASE_UNKNOWN,
    PostRecord,
    SourceHealth,
)
from isro_radar.normalize import (
    clean_whitespace,
    extract_ad_number,
    make_canonical_id,
    normalize_ad_number,
    normalize_issuing_body,
    normalize_url,
    parse_indian_date,
    stable_hash,
    utc_iso,
)
from isro_radar.pdf_parser import ParsedPdfResult, extract_gate_info, parse_pdf_bytes
from isro_radar.rules import classify_notice_type, is_stage_notice


_IGNORE_FORM_PDF_RE = re.compile(
    r"\b(?:bio[- ]?data|declaration|undertaking|obc\s+certificate|sc/st\s+certificate|format\s+of|noc\s+format|ta\s+form|checklist)\b",
    re.I,
)
_PRIORITY_PDF_RE = re.compile(
    r"\b(?:advt|advertisement|detailed|notification|corrigendum|addendum|extension|revised|cancel|vacancy|recruitment|notice)\b",
    re.I,
)
_APPLY_LINK_RE = re.compile(
    r"\b(?:apply\s+online|click\s+here\s+to\s+apply|online\s+application|registration\s+link|portal)\b",
    re.I,
)


@dataclass
class RunContext:
    fetcher: Fetcher
    ref_date_ist: date
    now_utc_iso: str
    http_cfg: dict[str, Any]
    applied_ids: set[str]
    pdf_count: int = 0
    detail_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    pdf_cache: dict[str, ParsedPdfResult] = field(default_factory=dict)

    @property
    def max_pdfs(self) -> int:
        return int(self.http_cfg.get("max_pdfs_per_run", 25))

    @property
    def max_pdf_bytes(self) -> int:
        return int(self.http_cfg.get("max_pdf_bytes", 15 * 1024 * 1024))

    def get_parsed_pdf(self, pdf_url: str) -> ParsedPdfResult | None:
        safe_url = normalize_url(pdf_url)
        if safe_url in self.pdf_cache:
            return self.pdf_cache[safe_url]
        if self.pdf_count >= self.max_pdfs:
            return None
        self.pdf_count += 1
        res = self.fetcher.get(safe_url, max_bytes=self.max_pdf_bytes, is_pdf=True)
        if not res.ok:
            parsed = ParsedPdfResult(
                ok=False,
                unreadable=True,
                unreadable_reason=f"Could not download PDF ({res.error or f'HTTP {res.status_code}'})",
            )
            self.pdf_cache[safe_url] = parsed
            return parsed
        parsed = parse_pdf_bytes(res.content)
        self.pdf_cache[safe_url] = parsed
        return parsed


@dataclass
class AdapterOutput:
    health: SourceHealth
    posts: list[PostRecord]


def is_within_lookback(iso_date: str | None, ref_date: date, lookback_days: int) -> bool:
    if not iso_date:
        return True
    try:
        d = date.fromisoformat(iso_date)
    except ValueError:
        return True
    return d >= (ref_date - timedelta(days=lookback_days))


def should_fetch_pdf_url(label: str, pdf_url: str) -> bool:
    combo = f"{label} {pdf_url}"
    if _IGNORE_FORM_PDF_RE.search(combo):
        return False
    return True


def parse_isro_detail_page(html_text: str, page_url: str) -> dict[str, Any]:
    """Parse ISRO detail pages (e.g. ICRB_Recruitment13.html, URSCRecruitment*.html)."""
    soup = BeautifulSoup(html_text, "html.parser")
    info: dict[str, Any] = {
        "heading": "",
        "ad_number_raw": None,
        "ad_date": None,
        "closing_date": None,
        "opening_date": None,
        "centre_raw": None,
        "area_of_work": None,
        "status_label": None,
        "remarks": "",
        "pdf_links": [],  # list[(label, abs_url)]
        "apply_url": None,
        "full_text": "",
    }
    main = soup.find("main") or soup
    h1 = main.find(["h1", "h2"], class_=re.compile(r"pageHeading", re.I)) or main.find("h1")
    if h1:
        # Remove breadcrumb child text so heading stays clean
        clone = BeautifulSoup(str(h1), "html.parser")
        for bc in clone.select(".breadCrumb"):
            bc.decompose()
        info["heading"] = clean_whitespace(clone.get_text(" "))

    # Parse key/value pairs from common-table
    for table in main.select("table"):
        for tr in table.find_all("tr"):
            cells = [clean_whitespace(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
            for i in range(0, len(cells) - 1, 2):
                key = cells[i].lower()
                val = cells[i + 1]
                if not val:
                    continue
                if "advertisement number" in key or "विज्ञापन संख्या" in key or "विज्ञापन संख्‍या" in key:
                    info["ad_number_raw"] = info["ad_number_raw"] or val
                elif "advertisement date" in key or "विज्ञापन दिनांक" in key:
                    info["ad_date"] = info["ad_date"] or parse_indian_date(val)
                elif "last date" in key or "closing date" in key or "अंतिम तिथि" in key:
                    info["closing_date"] = info["closing_date"] or parse_indian_date(val)
                elif "opening date" in key or "start date" in key:
                    info["opening_date"] = info["opening_date"] or parse_indian_date(val)
                elif "isro centre" in key or "इसरो केंद्र" in key:
                    info["centre_raw"] = info["centre_raw"] or val
                elif "area of work" in key or "कार्यक्षेत्र" in key:
                    info["area_of_work"] = info["area_of_work"] or val
                elif "status" in key or "स्थिति" in key:
                    info["status_label"] = info["status_label"] or val

    # Extract body text & links inside card contentdiv
    card = main.select_one(".card.contentdiv") or main
    info["full_text"] = clean_whitespace(card.get_text(" "))[:5000]

    # Remarks block text
    for el in card.find_all(["div", "p"]):
        txt = clean_whitespace(el.get_text(" "))
        if txt.lower() == "remarks":
            sibs = []
            for sib in el.find_next_siblings(["p", "div", "ul"]):
                st = clean_whitespace(sib.get_text(" "))
                if not st or st.lower() in {"forms", "links", "downloads"}:
                    break
                sibs.append(st)
            info["remarks"] = " ".join(sibs)[:1200]
            break

    pdf_links: list[tuple[str, str]] = []
    seen_pdfs: set[str] = set()
    for a in card.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        abs_url = normalize_url(urljoin(page_url, href))
        label = clean_whitespace(a.get_text(" ") or a.get("title") or "")
        if ".pdf" in href.lower():
            if abs_url not in seen_pdfs and should_fetch_pdf_url(label, abs_url):
                seen_pdfs.add(abs_url)
                pdf_links.append((label, abs_url))
        elif _APPLY_LINK_RE.search(f"{label} {href}") or "careers.sac.gov.in" in href.lower():
            if not info["apply_url"]:
                info["apply_url"] = abs_url

    # Prioritize detailed advertisement / corrigendum / extension PDFs first
    pdf_links.sort(key=lambda pair: (0 if _PRIORITY_PDF_RE.search(f"{pair[0]} {pair[1]}") else 1))
    info["pdf_links"] = pdf_links
    return info


def expand_pdf_into_records(
    *,
    parsed_pdf: ParsedPdfResult,
    pdf_url: str,
    base_record: PostRecord,
    source_id: str,
    ctx: RunContext,
) -> list[PostRecord]:
    """Expand a multi-post PDF into one PostRecord per post code (or enrich base_record)."""
    # Propagate ad-level PDF updates onto base_record
    if parsed_pdf.ad_number_raw and not base_record.ad_number_raw:
        base_record.ad_number_raw = parsed_pdf.ad_number_raw
        base_record.ad_number_norm = normalize_ad_number(parsed_pdf.ad_number_raw)
    if parsed_pdf.opening_date and not base_record.opening_date:
        base_record.opening_date = parsed_pdf.opening_date
    if parsed_pdf.extended_closing_date:
        base_record.closing_date = parsed_pdf.extended_closing_date
        if base_record.notice_type == "announcement":
            base_record.notice_type = "extension"
    elif parsed_pdf.closing_date and not base_record.closing_date:
        base_record.closing_date = parsed_pdf.closing_date
    if parsed_pdf.is_cancelled:
        base_record.is_cancelled = True
        base_record.notice_type = "cancellation"
    if parsed_pdf.text_hash:
        base_record.content_hash = parsed_pdf.text_hash
    if pdf_url not in base_record.pdf_urls:
        base_record.pdf_urls.append(pdf_url)

    if parsed_pdf.unreadable:
        base_record.pdf_unreadable = True
        base_record.pdf_unreadable_reason = parsed_pdf.unreadable_reason
        return [base_record]

    if not parsed_pdf.sections:
        # Single-post or narrative notice: enrich base_record with extracted GATE / text snippet
        gate_route, gate_detail = extract_gate_info(parsed_pdf.full_text)
        if gate_route and not base_record.gate_route:
            base_record.gate_route = gate_route
            base_record.gate_detail = gate_detail
        base_record.raw_snippet = clean_whitespace(
            f"{base_record.raw_snippet or ''} {parsed_pdf.full_text[:1500]}"
        )[:2200]
        return [base_record]

    # Multi-post PDF: emit each post code as its own independent PostRecord!
    records: list[PostRecord] = []
    # Keep the ad-level summary only marked as summary (superseded by post codes in dedup)
    if base_record.post_code_norm is None and base_record.ad_number_norm:
        summary_copy = PostRecord.from_dict(base_record.to_dict())
        summary_copy.is_ad_level_summary = True
        records.append(summary_copy)

    for sec in parsed_pdf.sections:
        cid = make_canonical_id(
            base_record.issuing_body,
            base_record.ad_number_norm,
            sec.post_code_norm,
            fallback_url=pdf_url,
            fallback_title=sec.heading,
        )
        rec = PostRecord(
            canonical_id=cid,
            issuing_body=base_record.issuing_body,
            centre_display=base_record.centre_display,
            ad_number_raw=base_record.ad_number_raw,
            ad_number_norm=base_record.ad_number_norm,
            post_code_raw=sec.post_code_raw,
            post_code_norm=sec.post_code_norm,
            title=sec.heading or base_record.title,
            role_summary=sec.role_summary or base_record.role_summary,
            discipline=sec.discipline or base_record.discipline,
            category=base_record.category,
            notice_type=base_record.notice_type
            if base_record.notice_type != "announcement"
            else classify_notice_type(sec.heading, is_cancelled=base_record.is_cancelled),
            opening_date=sec.opening_date or base_record.opening_date,
            closing_date=sec.closing_date or base_record.closing_date,
            ad_date=base_record.ad_date,
            vacancies=sec.vacancies,
            source_status_label=base_record.source_status_label,
            lifecycle_phase=PHASE_UNKNOWN,
            is_cancelled=base_record.is_cancelled,
            is_ad_level_summary=False,
            qualification_text=sec.qualification_text,
            experience_text=sec.experience_text,
            gate_route=sec.gate_route,
            gate_detail=sec.gate_detail,
            min_cgpa_or_pct=sec.min_cgpa_or_pct,
            cutoff_date_text=sec.cutoff_date_text,
            notice_url=base_record.notice_url,
            detail_url=base_record.detail_url,
            pdf_urls=list(base_record.pdf_urls),
            apply_url=base_record.apply_url,
            sources=[source_id],
            content_hash=stable_hash(clean_whitespace(sec.text).lower(), 16),
            last_seen_utc=ctx.now_utc_iso,
            raw_snippet=sec.text[:1800],
        )
        records.append(rec)
    return records


def build_error_health(source_id: str, url: str, error: str, *, status: str, robots_note: str | None = None) -> SourceHealth:
    return SourceHealth(
        source_id=source_id,
        url=url,
        status=status,
        checked_at_utc=utc_iso(),
        item_count=0,
        error=error,
        robots_note=robots_note,
        preserved_previous=True,
    )
