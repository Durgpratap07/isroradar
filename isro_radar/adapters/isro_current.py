"""Adapter for https://www.isro.gov.in/CurrentOpportunities.html (and linked detail pages/PDFs)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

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
    make_canonical_id,
    normalize_ad_number,
    normalize_issuing_body,
    normalize_url,
    parse_indian_date,
    stable_hash,
)
from isro_radar.rules import classify_notice_type, is_stage_notice


def _detect_header_map(row: Tag) -> tuple[dict[str, int], int] | None:
    """Detect column indices and stride from a header row (handles 4-, 5-, and 6-column centre tables)."""
    cells = row.find_all("div", class_=re.compile(r"(?:sub)?themed-grid-col"), recursive=False)
    if len(cells) < 4:
        return None
    labels = [clean_whitespace(c.get_text(" ")).lower() for c in cells]
    mapping: dict[str, int] = {}
    for idx, lbl in enumerate(labels):
        if "sl" in lbl and "no" in lbl:
            mapping["slno"] = idx
        elif "post" in lbl and "detail" not in lbl:
            mapping["post"] = idx
        elif "advt" in lbl or "advertisement" in lbl:
            mapping["advt"] = idx
        elif "opening" in lbl or "start" in lbl:
            mapping["open"] = idx
        elif "last date" in lbl or "closing" in lbl or "submission" in lbl:
            mapping["close"] = idx
        elif "detail" in lbl or "more" in lbl or "link" in lbl:
            mapping["details"] = idx
    # Must match at least 'post' and ('advt' or 'close' or 'open') to be treated as a real header row
    if "post" in mapping and ("advt" in mapping or "close" in mapping or "open" in mapping):
        return mapping, len(cells)
    return None


def _extract_row_cells(row: Tag) -> list[Tag]:
    return row.find_all("div", class_=re.compile(r"(?:sub)?themed-grid-col"), recursive=False)


def _cell_text(cells: list[Tag], idx: int | None) -> str:
    if idx is None or idx >= len(cells):
        return ""
    return clean_whitespace(cells[idx].get_text(" "))


def _cell_link(cells: list[Tag], idx: int | None, base_url: str) -> str | None:
    target = cells[idx] if (idx is not None and idx < len(cells)) else (cells[-1] if cells else None)
    if target is None:
        return None
    a = target.find("a", href=True)
    if not a:
        return None
    href = a["href"].strip()
    if not href or href.startswith("#") or href.lower().startswith("javascript:"):
        return None
    return normalize_url(urljoin(base_url, href))


def run_isro_current(source_cfg: dict[str, Any], ctx: RunContext) -> AdapterOutput:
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
    # Build tab-id -> centre label map from top nav tabs
    tab_labels: dict[str, str] = {}
    for a in soup.select('a[href^="#tab-"], a[href^="#tab"]'):
        href = (a.get("href") or "").lstrip("#")
        label = clean_whitespace(a.get_text(" "))
        if href and label and not re.fullmatch(r"20\d{2}", label):
            tab_labels[href] = label

    rows_found: list[dict[str, Any]] = []
    # Walk top-level tab panes (avoid double-counting nested year panes by tracking seen elements)
    seen_row_ids: set[int] = set()
    for pane in soup.select("div.tab-pane"):
        pane_id = pane.get("id") or ""
        # Resolve centre name from closest parent pane having p.pMain or tab_labels
        centre_hint = tab_labels.get(pane_id, "")
        parent_pane = pane
        while not centre_hint and parent_pane is not None:
            pm = parent_pane.find("p", class_="pMain", recursive=True)
            if pm and parent_pane.get("id") in tab_labels:
                centre_hint = tab_labels[parent_pane.get("id")]
                break
            if pm and parent_pane.get("id", "").startswith("tab-"):
                centre_hint = clean_whitespace(pm.get_text(" "))
                break
            parent_pane = parent_pane.find_parent("div", class_="tab-pane")
        if not centre_hint:
            pm = pane.find("p", class_="pMain")
            if pm:
                centre_hint = clean_whitespace(pm.get_text(" "))

        # Detect archive year from tab label/id (e.g. tab2018 -> 2018) so undated 2013-2024 archives are not flagged as live
        year_m = re.search(r"(20\d{2})", pane_id)
        pane_year = int(year_m.group(1)) if year_m else None
        if pane_year is None:
            yr_link = soup.find("a", href=f"#{pane_id}")
            if yr_link:
                lm = re.fullmatch(r"\s*(20\d{2})\s*", yr_link.get_text(" "))
                if lm:
                    pane_year = int(lm.group(1))

        header_map: dict[str, int] | None = None
        header_stride: int = 6
        for row in pane.find_all("div", class_=re.compile(r"\brow\b")):
            if id(row) in seen_row_ids:
                continue
            # Only consider leaf grid rows (not wrapper rows containing nested header+data rows)
            child_cells = _extract_row_cells(row)
            if len(child_cells) < 4:
                continue
            seen_row_ids.add(id(row))
            maybe_header = _detect_header_map(row)
            if maybe_header is not None:
                header_map, header_stride = maybe_header
                continue

            # Real site quirk: list.min.js tabs jam MULTIPLE records sequentially inside ONE div.row.list!
            # Chunk child_cells by header_stride (e.g. 18 cells / 6 = 3 rows; 8 cells / 4 = 2 rows).
            hmap = header_map or {"slno": 0, "post": 1, "advt": 2, "open": 3, "close": 4, "details": 5}
            stride = header_stride if header_stride >= 4 else 6
            if len(child_cells) % stride != 0:
                if len(child_cells) % 6 == 0:
                    stride = 6
                elif len(child_cells) % 4 == 0:
                    stride = 4
                else:
                    stride = len(child_cells)

            for offset in range(0, len(child_cells), stride):
                row_cells = child_cells[offset : offset + stride]
                if len(row_cells) < 4:
                    continue
                if stride == 4 and "open" not in hmap:
                    local_map = hmap
                elif stride == 4:
                    local_map = {"slno": 0, "post": 1, "advt": 2, "details": 3}
                else:
                    local_map = hmap

                post_title = _cell_text(row_cells, local_map.get("post"))
                advt_raw = _cell_text(row_cells, local_map.get("advt")) or None
                open_raw = _cell_text(row_cells, local_map.get("open"))
                close_raw = _cell_text(row_cells, local_map.get("close"))
                detail_url = _cell_link(row_cells, local_map.get("details"), url)

                if not post_title or post_title.lower() == "post":
                    continue

                opening_date = parse_indian_date(open_raw)
                closing_date = parse_indian_date(close_raw)
                # Detect legacy archive year from ad number (e.g. 2016) or tab year when no closing date exists
                ad_yr_m = re.search(r"\b(20\d{2})\b", advt_raw or "")
                ad_year = int(ad_yr_m.group(1)) if ad_yr_m else pane_year
                is_legacy = bool(
                    not closing_date
                    and not opening_date
                    and (
                        (ad_year is not None and ad_year <= ctx.ref_date_ist.year - 2)
                        or (re.search(r"\bVSSC\s*[-–]?\s*(\d{3})\b", advt_raw or "", re.I) and int(re.search(r"\bVSSC\s*[-–]?\s*(\d{3})\b", advt_raw or "", re.I).group(1)) < 325)
                    )
                )
                issuing_body, centre_display = normalize_issuing_body(
                    f"{advt_raw or ''} {centre_hint}",
                    fallback_body=centre_hint or "ISRO",
                )
                rows_found.append(
                    {
                        "title": post_title,
                        "advt_raw": advt_raw,
                        "opening_date": opening_date,
                        "closing_date": closing_date,
                        "detail_url": detail_url,
                        "issuing_body": issuing_body,
                        "centre_display": centre_display,
                        "is_legacy": is_legacy,
                    }
                )

    if not rows_found:
        return AdapterOutput(
            health=SourceHealth(
                source_id=source_id,
                url=url,
                status=SOURCE_EMPTY,
                checked_at_utc=ctx.now_utc_iso,
                item_count=0,
                error="Parsed zero rows from CurrentOpportunities.html (possible DOM change or empty response)",
                robots_note=res.robots_note,
                preserved_previous=True,
            ),
            posts=[],
        )

    posts: list[PostRecord] = []
    details_fetched = 0
    for item in rows_found:
        advt_raw = item["advt_raw"]
        advt_norm = normalize_ad_number(advt_raw)
        detail_url = item["detail_url"]
        cid = make_canonical_id(
            item["issuing_body"],
            advt_norm,
            None,
            fallback_url=detail_url,
            fallback_title=item["title"],
        )
        notice_type = classify_notice_type(item["title"])
        rec = PostRecord(
            canonical_id=cid,
            issuing_body=item["issuing_body"],
            centre_display=item["centre_display"],
            ad_number_raw=advt_raw,
            ad_number_norm=advt_norm,
            title=item["title"],
            notice_type=notice_type,
            opening_date=item["opening_date"],
            closing_date=item["closing_date"],
            source_status_label="legacy_archive" if item.get("is_legacy") else None,
            is_ad_level_summary=bool(advt_norm),
            notice_url=url,
            detail_url=detail_url,
            sources=[source_id],
            content_hash=stable_hash(
                f"{item['issuing_body']}|{advt_norm}|{item['title'].lower()}|{item['opening_date']}|{item['closing_date']}",
                16,
            ),
            last_seen_utc=ctx.now_utc_iso,
        )

        # Follow detail page only for recent/active/undated non-legacy rows (skip decade-old archives)
        ref_date_for_lookback = item["closing_date"] or item["opening_date"]
        should_follow = (
            not item.get("is_legacy")
            and bool(detail_url)
            and is_within_lookback(ref_date_for_lookback, ctx.ref_date_ist, lookback)
        )
        # Also follow if the row is SAC or ICRB recent (without a date)
        if should_follow and detail_url and (detail_url in ctx.detail_cache or details_fetched < max_details):
            dinfo = ctx.detail_cache.get(detail_url)
            if dinfo is None:
                dres = ctx.fetcher.get(detail_url)
                details_fetched += 1
                if dres.ok:
                    dinfo = parse_isro_detail_page(dres.text(), detail_url)
                    ctx.detail_cache[detail_url] = dinfo
            if dinfo:
                if dinfo.get("ad_number_raw") and not rec.ad_number_raw:
                    rec.ad_number_raw = dinfo["ad_number_raw"]
                    rec.ad_number_norm = normalize_ad_number(dinfo["ad_number_raw"])
                    rec.canonical_id = make_canonical_id(rec.issuing_body, rec.ad_number_norm, None, detail_url, rec.title)
                if dinfo.get("opening_date") and not rec.opening_date:
                    rec.opening_date = dinfo["opening_date"]
                if dinfo.get("closing_date"):
                    rec.closing_date = dinfo["closing_date"]
                if dinfo.get("ad_date"):
                    rec.ad_date = dinfo["ad_date"]
                if dinfo.get("status_label"):
                    rec.source_status_label = dinfo["status_label"]
                if dinfo.get("apply_url"):
                    rec.apply_url = dinfo["apply_url"]
                remarks = dinfo.get("remarks") or ""
                if remarks:
                    rec.raw_snippet = clean_whitespace(f"{rec.title} {remarks}")[:2000]
                    rec.notice_type = classify_notice_type(f"{rec.title} {remarks}")
                    if rec.notice_type == "cancellation":
                        rec.is_cancelled = True
                for _, pdf_url in dinfo.get("pdf_links") or []:
                    if pdf_url not in rec.pdf_urls:
                        rec.pdf_urls.append(pdf_url)

                # Parse top recruitment PDF only when notice isn't an expired archive or non-applied stage update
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

        posts.append(rec)

    return AdapterOutput(
        health=SourceHealth(
            source_id=source_id,
            url=url,
            status=SOURCE_OK,
            checked_at_utc=ctx.now_utc_iso,
            item_count=len(rows_found),
            last_success_utc=ctx.now_utc_iso,
            robots_note=res.robots_note,
        ),
        posts=posts,
    )
