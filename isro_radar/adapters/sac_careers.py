"""Adapter for https://www.sac.gov.in/careers (notice paragraphs + /file/career/ PDFs)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from isro_radar.adapters.base import (
    AdapterOutput,
    RunContext,
    build_error_health,
    expand_pdf_into_records,
    is_within_lookback,
)
from isro_radar.models import (
    SOURCE_EMPTY,
    SOURCE_ERROR,
    SOURCE_OK,
    SOURCE_UNVERIFIED,
    PostRecord,
    SourceHealth,
)
from isro_radar.normalize import (
    clean_whitespace,
    extract_ad_number,
    extract_post_codes,
    make_canonical_id,
    normalize_ad_number,
    normalize_url,
    parse_indian_date,
    stable_hash,
)
from isro_radar.rules import classify_notice_type, is_stage_notice


_SIZE_SUFFIX_RE = re.compile(r"\(\s*[\d,.]+\s*(?:KB|MB|GB)\s*,?\s*\)\s*$", re.I)
_CLOSING_INLINE_RE = re.compile(
    r"(?:extended\s+(?:up\s*to|till|until)|last\s+date(?:\s+is)?|closing\s+date(?:\s+is)?)\s*[:\-]?\s*"
    r"(\d{1,2}[./\-]\d{1,2}[./\-]20\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s*20\d{2})",
    re.I,
)


def _strip_notice_noise(text: str) -> str:
    s = clean_whitespace(text)
    s = _SIZE_SUFFIX_RE.sub("", s)
    s = s.strip(' "\'“”')
    return s


def run_sac_careers(source_cfg: dict[str, Any], ctx: RunContext) -> AdapterOutput:
    source_id = source_cfg["id"]
    url = source_cfg["url"]
    lookback = int(source_cfg.get("lookback_days_for_details", 180))
    fetch_pdfs = bool(source_cfg.get("fetch_pdfs", True))

    res = ctx.fetcher.get(url)
    if not res.ok:
        return AdapterOutput(
            health=build_error_health(
                source_id,
                url,
                res.error or f"HTTP {res.status_code}",
                status=SOURCE_UNVERIFIED if res.unverified else SOURCE_ERROR,
                robots_note=res.robots_note,
            ),
            posts=[],
        )

    soup = BeautifulSoup(res.text(), "html.parser")
    # Locate portal apply link (e.g. https://careers.sac.gov.in)
    portal_apply_url: str | None = None
    for a in soup.find_all("a", href=True):
        if "careers.sac.gov.in" in a["href"].lower():
            portal_apply_url = normalize_url(a["href"])
            break

    raw_items: list[tuple[str, list[str], str | None]] = []
    seen_items: set[tuple[str, tuple[str, ...]]] = set()
    # Primary real structure verified on 2026-12-29: multiple div.text-justify blocks exist
    # (first may be empty) and unclosed <p> tags can nest active notices inside each other.
    # BeautifulSoup automatically ignores HTML-commented old notices (<!-- <p> ... -->).
    for container in soup.select("div.text-justify"):
        for p in container.find_all("p"):
            # Skip wrapper <p> elements whose own direct content wraps another <p> with notices
            if p.find("p"):
                # Extract only direct text/links belonging to this <p> before its first nested <p>
                own_links = []
                own_parts = []
                for child in p.children:
                    if getattr(child, "name", None) == "p":
                        break
                    if hasattr(child, "get_text"):
                        own_parts.append(child.get_text(" "))
                        if getattr(child, "name", None) == "a" and child.get("href"):
                            own_links.append(child)
                        if hasattr(child, "find_all"):
                            own_links.extend(child.find_all("a", href=True))
                    else:
                        own_parts.append(str(child))
                text = _strip_notice_noise(" ".join(own_parts))
                anchors = own_links
            else:
                text = _strip_notice_noise(p.get_text(" "))
                anchors = p.find_all("a", href=True)

            if not text or len(text) < 12:
                continue
            pdfs: list[str] = []
            ext_link: str | None = None
            for a in anchors:
                href = a["href"].strip()
                if not href or href.startswith("#") or "/cdn-cgi/" in href:
                    continue
                if any(nav in href.lower() for nav in ("/questionpapers", "/careerforms")):
                    continue
                abs_url = normalize_url(urljoin(url, href))
                if ".pdf" in href.lower():
                    if abs_url not in pdfs:
                        pdfs.append(abs_url)
                elif abs_url.startswith("http"):
                    ext_link = ext_link or abs_url
            key = (text.lower(), tuple(pdfs))
            if key in seen_items:
                continue
            # Require either a PDF link, an external notice link, or explicit notice/advt wording
            if not pdfs and not ext_link and not re.search(r"advt|notice|result|cbt|written\s+test|skill\s+test|interview|application|recruitment", text, re.I):
                continue
            seen_items.add(key)
            raw_items.append((text, pdfs, ext_link))

    # Also check #example1 tbody rows in case SAC populates the DataTable later
    for tr in soup.select("#example1 tbody tr"):
        text = _strip_notice_noise(tr.get_text(" "))
        if not text:
            continue
        pdfs = [
            normalize_url(urljoin(url, a["href"].strip()))
            for a in tr.find_all("a", href=True)
            if ".pdf" in a["href"].lower()
        ]
        key = (text.lower(), tuple(pdfs))
        if key not in seen_items:
            seen_items.add(key)
            raw_items.append((text, pdfs, None))

    if not raw_items:
        return AdapterOutput(
            health=SourceHealth(
                source_id=source_id,
                url=url,
                status=SOURCE_EMPTY,
                checked_at_utc=ctx.now_utc_iso,
                item_count=0,
                error="Parsed zero notices from sac.gov.in/careers (possible DOM change)",
                robots_note=res.robots_note,
                preserved_previous=True,
            ),
            posts=[],
        )

    posts: list[PostRecord] = []
    for text, pdfs, ext_link in raw_items:
        ad_raw = extract_ad_number(text)
        ad_norm = normalize_ad_number(ad_raw)
        dated_m = re.search(r"\bdated\s+([0-9A-Za-z.,/\-\s]{6,22})", text, re.I)
        ad_date = parse_indian_date(dated_m.group(1)) if dated_m else None
        close_m = _CLOSING_INLINE_RE.search(text)
        closing_date = parse_indian_date(close_m.group(1)) if close_m else None
        notice_type = classify_notice_type(text)
        post_codes = extract_post_codes(text)
        pc_norm = post_codes[0] if len(post_codes) == 1 else None
        pc_raw = re.sub(r"^PC-", "", pc_norm) if pc_norm else None

        # Use normalized title+ad hash for cosmetic-edit resilience (ignore renamed PDF filenames!)
        fallback_ref = ext_link or (pdfs[0] if pdfs and not ad_norm else None)
        cid = make_canonical_id(
            "SAC",
            ad_norm,
            pc_norm,
            fallback_url=fallback_ref if not ad_norm else None,
            fallback_title=text,
        )
        # If multiple notices under the same ad are distinct stage updates, include notice_type in fallback key?
        # Keep regular announcement/extension/corrigendum tied to canonical ad/post ID so extensions update the same post!
        if ad_norm and is_stage_notice(notice_type):
            stage_key = stable_hash(f"{notice_type}|{text.lower()[:120]}", 6)
            cid = f"SAC|{ad_norm}|{pc_norm or 'ADVT'}|{notice_type.upper()}-{stage_key}"

        rec = PostRecord(
            canonical_id=cid,
            issuing_body="SAC",
            centre_display="SAC Ahmedabad",
            ad_number_raw=ad_raw,
            ad_number_norm=ad_norm,
            post_code_raw=pc_raw,
            post_code_norm=pc_norm,
            title=text,
            ad_date=ad_date,
            closing_date=closing_date,
            notice_type=notice_type,
            is_cancelled=(notice_type == "cancellation"),
            is_ad_level_summary=bool(ad_norm and not pc_norm and not is_stage_notice(notice_type)),
            notice_url=url,
            detail_url=ext_link,
            pdf_urls=list(pdfs),
            apply_url=portal_apply_url if not is_stage_notice(notice_type) and notice_type != "cancellation" else None,
            sources=[source_id],
            content_hash=stable_hash(f"SAC|{ad_norm}|{text.lower()}", 16),
            last_seen_utc=ctx.now_utc_iso,
            raw_snippet=text[:1000],
        )

        # Fetch PDFs for recent non-stage announcements, extensions, corrigenda, cancellations
        should_read_pdf = (
            fetch_pdfs
            and bool(pdfs)
            and not is_stage_notice(notice_type)
            and is_within_lookback(ad_date or closing_date, ctx.ref_date_ist, lookback)
        )
        if should_read_pdf:
            parsed = ctx.get_parsed_pdf(pdfs[0])
            if parsed is not None:
                posts.extend(
                    expand_pdf_into_records(
                        parsed_pdf=parsed,
                        pdf_url=pdfs[0],
                        base_record=rec,
                        source_id=source_id,
                        ctx=ctx,
                    )
                )
                continue

        posts.append(rec)

    return AdapterOutput(
        health=SourceHealth(
            source_id=source_id,
            url=url,
            status=SOURCE_OK,
            checked_at_utc=ctx.now_utc_iso,
            item_count=len(raw_items),
            last_success_utc=ctx.now_utc_iso,
            robots_note=res.robots_note,
        ),
        posts=posts,
    )
