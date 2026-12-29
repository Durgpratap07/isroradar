"""Adapter for https://www.isro.gov.in/Careers.html (recruitment notices, revisions, results)."""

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
    parse_isro_detail_page,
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
    normalize_issuing_body,
    normalize_url,
    parse_indian_date,
    stable_hash,
)
from isro_radar.rules import classify_notice_type, is_stage_notice


def run_isro_careers(source_cfg: dict[str, Any], ctx: RunContext) -> AdapterOutput:
    source_id = source_cfg["id"]
    url = source_cfg["url"]
    lookback = int(source_cfg.get("lookback_days_for_details", 180))
    fetch_pdfs = bool(source_cfg.get("fetch_pdfs", True))
    max_details = int(ctx.http_cfg.get("max_detail_pages_per_source", 30))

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
    links = soup.select("table.content-table td.news a[href]")
    if not links:
        # Fallback in case table class changes slightly
        links = soup.select("tbody.list td.news a[href]")

    if not links:
        return AdapterOutput(
            health=SourceHealth(
                source_id=source_id,
                url=url,
                status=SOURCE_EMPTY,
                checked_at_utc=ctx.now_utc_iso,
                item_count=0,
                error="Parsed zero notices from Careers.html (possible DOM change)",
                robots_note=res.robots_note,
                preserved_previous=True,
            ),
            posts=[],
        )

    posts: list[PostRecord] = []
    details_fetched = 0
    for a in links:
        raw_title = clean_whitespace(a.get("title") or a.get_text(" "))
        title = re.sub(r"\s*Read\s+More\s*$", "", raw_title, flags=re.I).strip()
        if not title:
            continue
        href = (a.get("href") or "").strip()
        target_url = normalize_url(urljoin(url, href)) if href else None
        ad_raw = extract_ad_number(title)
        ad_norm = normalize_ad_number(ad_raw)
        issuing_body, centre_display = normalize_issuing_body(f"{ad_raw or ''} {title}", fallback_body="ISRO")
        dated_m = re.search(r"\bdated\s+([0-9A-Za-z.,/\-\s]{6,22})", title, re.I)
        ad_date = parse_indian_date(dated_m.group(1)) if dated_m else None
        notice_type = classify_notice_type(title)
        post_codes = extract_post_codes(title)
        pc_norm = post_codes[0] if len(post_codes) == 1 else None
        pc_raw = re.sub(r"^PC-", "", pc_norm) if pc_norm else None

        cid = make_canonical_id(issuing_body, ad_norm, pc_norm, fallback_url=target_url, fallback_title=title)
        rec = PostRecord(
            canonical_id=cid,
            issuing_body=issuing_body,
            centre_display=centre_display,
            ad_number_raw=ad_raw,
            ad_number_norm=ad_norm,
            post_code_raw=pc_raw,
            post_code_norm=pc_norm,
            title=title,
            ad_date=ad_date,
            notice_type=notice_type,
            is_cancelled=(notice_type == "cancellation"),
            is_ad_level_summary=bool(ad_norm and not pc_norm and not is_stage_notice(notice_type)),
            notice_url=url,
            detail_url=target_url if target_url and ".pdf" not in target_url.lower() else None,
            pdf_urls=[target_url] if target_url and ".pdf" in target_url.lower() else [],
            sources=[source_id],
            content_hash=stable_hash(f"{issuing_body}|{ad_norm}|{title.lower()}", 16),
            last_seen_utc=ctx.now_utc_iso,
            raw_snippet=title[:1000],
        )

        # Follow HTML detail page for recent items
        if (
            rec.detail_url
            and is_within_lookback(ad_date, ctx.ref_date_ist, lookback)
            and (rec.detail_url in ctx.detail_cache or details_fetched < max_details)
        ):
            dinfo = ctx.detail_cache.get(rec.detail_url)
            if dinfo is None:
                dres = ctx.fetcher.get(rec.detail_url)
                details_fetched += 1
                if dres.ok:
                    dinfo = parse_isro_detail_page(dres.text(), rec.detail_url)
                    ctx.detail_cache[rec.detail_url] = dinfo
            if dinfo:
                if dinfo.get("ad_number_raw") and not rec.ad_number_raw:
                    rec.ad_number_raw = dinfo["ad_number_raw"]
                    rec.ad_number_norm = normalize_ad_number(dinfo["ad_number_raw"])
                    rec.canonical_id = make_canonical_id(rec.issuing_body, rec.ad_number_norm, rec.post_code_norm, rec.detail_url, rec.title)
                if dinfo.get("opening_date") and not rec.opening_date:
                    rec.opening_date = dinfo["opening_date"]
                if dinfo.get("closing_date"):
                    rec.closing_date = dinfo["closing_date"]
                if dinfo.get("ad_date") and not rec.ad_date:
                    rec.ad_date = dinfo["ad_date"]
                if dinfo.get("status_label"):
                    rec.source_status_label = dinfo["status_label"]
                if dinfo.get("apply_url"):
                    rec.apply_url = dinfo["apply_url"]
                remarks = dinfo.get("remarks") or ""
                if remarks:
                    rec.raw_snippet = clean_whitespace(f"{title} {remarks}")[:2000]
                for _, pdf_url in dinfo.get("pdf_links") or []:
                    if pdf_url not in rec.pdf_urls:
                        rec.pdf_urls.append(pdf_url)

                is_expired = bool(rec.closing_date and rec.closing_date < ctx.ref_date_ist.isoformat())
                if fetch_pdfs and rec.pdf_urls and not is_expired and not is_stage_notice(rec.notice_type):
                    parsed = ctx.get_parsed_pdf(rec.pdf_urls[0])
                    if parsed is not None:
                        posts.extend(
                            expand_pdf_into_records(
                                parsed_pdf=parsed,
                                pdf_url=rec.pdf_urls[0],
                                base_record=rec,
                                source_id=source_id,
                                ctx=ctx,
                            )
                        )
                        continue

        # Direct PDF link on Careers.html
        if fetch_pdfs and rec.pdf_urls and not rec.detail_url and not is_stage_notice(rec.notice_type):
            parsed = ctx.get_parsed_pdf(rec.pdf_urls[0])
            if parsed is not None:
                posts.extend(
                    expand_pdf_into_records(
                        parsed_pdf=parsed,
                        pdf_url=rec.pdf_urls[0],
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
            item_count=len(links),
            last_success_utc=ctx.now_utc_iso,
            robots_note=res.robots_note,
        ),
        posts=posts,
    )
