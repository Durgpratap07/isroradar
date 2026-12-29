"""Shared pytest fixtures and offline HTTP/PDF helpers."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from isro_radar.http_client import FetchResult
from isro_radar.normalize import normalize_url

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class FakeFetcher:
    """Deterministic offline fetcher mapping normalized URLs -> FetchResult."""

    def __init__(self, responses: dict[str, FetchResult | bytes | str]) -> None:
        self._responses: dict[str, FetchResult] = {}
        for url, val in responses.items():
            norm = normalize_url(url)
            if isinstance(val, FetchResult):
                self._responses[norm] = val
            elif isinstance(val, bytes):
                self._responses[norm] = FetchResult(
                    url=norm,
                    final_url=norm,
                    status_code=200,
                    content=val,
                    content_type="application/pdf" if val.startswith(b"%PDF") else "text/html; charset=utf-8",
                )
            else:
                self._responses[norm] = FetchResult(
                    url=norm,
                    final_url=norm,
                    status_code=200,
                    content=val.encode("utf-8"),
                    content_type="text/html; charset=utf-8",
                )
        self.calls: list[str] = []

    def get(self, url: str, *, max_bytes: int | None = None, is_pdf: bool = False) -> FetchResult:
        norm = normalize_url(url)
        self.calls.append(norm)
        if norm in self._responses:
            return self._responses[norm]
        return FetchResult(
            url=norm,
            final_url=norm,
            status_code=404,
            content=b"",
            content_type="text/plain",
            error="HTTP 404 (not in fake fixture map)",
            unverified=True,
        )


def make_pdf_bytes(pages: list[str]) -> bytes:
    """Create a real valid PDF in memory via PyMuPDF for offline parser tests."""
    doc = pymupdf.open()
    for page_text in pages:
        page = doc.new_page(width=595, height=842)
        rect = pymupdf.Rect(40, 40, 555, 800)
        page.insert_textbox(rect, page_text, fontsize=10, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def make_blank_scanned_pdf_bytes() -> bytes:
    """Create a valid PDF with zero selectable text to simulate a scanned image PDF."""
    doc = pymupdf.open()
    doc.new_page(width=595, height=842)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def base_profile() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "degree": "BE",
        "branch": "Electronics and Communication Engineering",
        "branch_aliases": [
            "electronics and communication",
            "electronics & communication",
            "electronics and telecommunication",
            "electronics & telecommunication",
            "ece",
            "e&tc",
        ],
        "graduation_year": 2027,
        "exact_graduation_date": None,
        "cgpa": 7.8,
        "cgpa_scale": 10.0,
        "experience_years": 0,
        "is_fresher": True,
        "has_prior_diploma": True,
        "diploma_branch": None,
        "diploma_class": None,
        "valid_gate_score": None,
        "preferred_centres": ["SAC"],
        "location_scope": "all_india",
        "alerts": {
            "enable_diploma_technical_assistant": False,
            "enable_apprenticeships": False,
            "enable_failure_warning_after_hours": None,
        },
    }


@pytest.fixture
def base_sources() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "http": {
            "max_detail_pages_per_source": 20,
            "max_pdfs_per_run": 20,
            "max_pdf_bytes": 10 * 1024 * 1024,
            "respect_robots_txt": False,
        },
        "sources": [
            {
                "id": "isro_current",
                "adapter": "isro_current",
                "url": "https://www.isro.gov.in/CurrentOpportunities.html",
                "enabled": True,
                "lookback_days_for_details": 365,
                "fetch_pdfs": True,
            },
            {
                "id": "isro_careers",
                "adapter": "isro_careers",
                "url": "https://www.isro.gov.in/Careers.html",
                "enabled": True,
                "lookback_days_for_details": 365,
                "fetch_pdfs": True,
            },
            {
                "id": "sac_careers",
                "adapter": "sac_careers",
                "url": "https://www.sac.gov.in/careers",
                "enabled": True,
                "lookback_days_for_details": 365,
                "fetch_pdfs": True,
            },
            {
                "id": "sac_portal",
                "adapter": "sac_portal",
                "url": "https://careers.sac.gov.in/",
                "enabled": True,
                "fetch_pdfs": False,
            },
        ],
    }


@pytest.fixture
def ref_date() -> date:
    return date(2027, 6, 1)


@pytest.fixture
def ref_dt() -> datetime:
    # 2027-06-01 08:17 IST == 02:47 UTC
    return datetime(2027, 6, 1, 2, 47, 0, tzinfo=timezone.utc)
