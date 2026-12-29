"""Adapter for https://careers.sac.gov.in/ (confirms live registration windows; separates apprenticeships)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from isro_radar.adapters.base import AdapterOutput, RunContext, build_error_health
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
from isro_radar.rules import classify_notice_type


_OPEN_DATE_RE = re.compile(
    r"(?:open(?:ing)?\s*(?:date|from)|from|start(?:s)?)\s*[:\-]?\s*"
    r"(\d{1,2}[./\-]\d{1,2}[./\-]20\d{2}|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s*20\d{2})",
    re.I,
)
_CLOSE_DATE_RE = re.compile(
    r"(?:last\s+date|closing\s+date|closes?\s+on|till|up\s*to)\s*[:\-]?\s*"
    r"(\d{1,2}[./\-]\d{1,2}[./\-]20\d{2}|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s*20\d{2})",
    re.I,
)
_APPRENTICE_SECTION_RE = re.compile(r"\bapprentice(?:ship|s)?\b", re.I)


def run_sac_portal(source_cfg: dict[str, Any], ctx: RunContext) -> AdapterOutput:
    source_id = source_cfg["id"]
    url = source_cfg["url"]

    res = ctx.fetcher.get(url)
    if not res.ok:
        # careers.sac.gov.in may time out or block non-browser networks — record unverified honestly!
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
    candidates: list[tuple[str, str, str | None, str | None]] = []  # (text, apply_url, section_hint, pdf_url)

    # Strategy 1: parse table rows
    for tr in soup.find_all("tr"):
        cells = [clean_whitespace(c.get_text(" ")) for c in tr.find_all(["td"])]
        if not cells:
            continue
        row_text = " | ".join(c for c in cells if c)
        if len(row_text) < 10:
            continue
        heading = tr.find_previous(["h1", "h2", "h3", "h4"])
        section_hint = clean_whitespace(heading.get_text(" ")) if heading else ""
        apply_link: str | None = None
        pdf_link: str | None = None
        for a in tr.find_all("a", href=True):
            abs_u = normalize_url(urljoin(url, a["href"].strip()))
            if ".pdf" in abs_u.lower():
                pdf_link = pdf_link or abs_u
            elif not abs_u.lower().startswith(("javascript:", "mailto:")):
                apply_link = apply_link or abs_u
        candidates.append((row_text, apply_link or url, section_hint, pdf_link))

    # Strategy 2: fallback to list items / cards mentioning Advt or Apply or Apprentice
    if not candidates:
        for el in soup.select("li, .card, .panel, .list-group-item"):
            txt = clean_whitespace(el.get_text(" "))
            if len(txt) < 15 or not re.search(r"advt|scientist|engineer|apprentice|apply|recruitment", txt, re.I):
                continue
            heading = el.find_previous(["h1", "h2", "h3", "h4"])
            section_hint = clean_whitespace(heading.get_text(" ")) if heading else ""
            a = el.find("a", href=True)
            href = normalize_url(urljoin(url, a["href"].strip())) if a else url
            pdf_link = href if ".pdf" in href.lower() else None
            candidates.append((txt, url if pdf_link else href, section_hint, pdf_link))

    if not candidates:
        return AdapterOutput(
            health=SourceHealth(
                source_id=source_id,
                url=url,
                status=SOURCE_EMPTY,
                checked_at_utc=ctx.now_utc_iso,
                item_count=0,
                error="Portal reachable but zero recruitment rows detected (may require JavaScript or changed layout; recorded unverified)",
                robots_note=res.robots_note,
                preserved_previous=True,
            ),
            posts=[],
        )

    posts: list[PostRecord] = []
    for txt, apply_url, section_hint, pdf_url in candidates:
        ad_raw = extract_ad_number(txt)
        ad_norm = normalize_ad_number(ad_raw)
        is_apprentice = bool(_APPRENTICE_SECTION_RE.search(f"{section_hint or ''} {txt}"))
        post_codes = extract_post_codes(txt)
        pc_norm = post_codes[0] if len(post_codes) == 1 else None
        pc_raw = re.sub(r"^PC-", "", pc_norm) if pc_norm else None

        open_m = _OPEN_DATE_RE.search(txt)
        close_m = _CLOSE_DATE_RE.search(txt)
        opening_date = parse_indian_date(open_m.group(1)) if open_m else None
        closing_date = parse_indian_date(close_m.group(1)) if close_m else None

        cid = make_canonical_id(
            "SAC",
            ad_norm,
            pc_norm,
            fallback_url=apply_url if not ad_norm else None,
            fallback_title=txt,
        )
        notice_type = classify_notice_type(txt)
        posts.append(
            PostRecord(
                canonical_id=cid,
                issuing_body="SAC",
                centre_display="SAC Ahmedabad",
                ad_number_raw=ad_raw,
                ad_number_norm=ad_norm,
                post_code_raw=pc_raw,
                post_code_norm=pc_norm,
                title=txt[:280],
                category="apprenticeship" if is_apprentice else "regular",
                notice_type=notice_type,
                opening_date=opening_date,
                closing_date=closing_date,
                is_cancelled=(notice_type == "cancellation"),
                is_ad_level_summary=bool(ad_norm and not pc_norm),
                notice_url=url,
                pdf_urls=[pdf_url] if pdf_url else [],
                apply_url=apply_url,
                sources=[source_id],
                content_hash=stable_hash(f"SAC_PORTAL|{ad_norm}|{pc_norm}|{txt.lower()}", 16),
                last_seen_utc=ctx.now_utc_iso,
                raw_snippet=txt[:1000],
            )
        )

    return AdapterOutput(
        health=SourceHealth(
            source_id=source_id,
            url=url,
            status=SOURCE_OK,
            checked_at_utc=ctx.now_utc_iso,
            item_count=len(posts),
            last_success_utc=ctx.now_utc_iso,
            robots_note=res.robots_note,
        ),
        posts=posts,
    )
