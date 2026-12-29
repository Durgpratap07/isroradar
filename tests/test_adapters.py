"""Tests for all 4 official source adapters against real-DOM-matched fixtures."""

from __future__ import annotations

from datetime import date

from isro_radar.adapters.base import RunContext
from isro_radar.adapters.isro_careers import run_isro_careers
from isro_radar.adapters.isro_current import run_isro_current
from isro_radar.adapters.sac_careers import run_sac_careers
from isro_radar.adapters.sac_portal import run_sac_portal
from isro_radar.http_client import FetchResult
from isro_radar.models import PHASE_CLOSED, SOURCE_EMPTY, SOURCE_OK, SOURCE_UNVERIFIED
from isro_radar.normalize import normalize_url
from isro_radar.rules import evaluate_post
from tests.conftest import FIXTURES_DIR, FakeFetcher, make_pdf_bytes


def _ctx(fetcher: FakeFetcher, ref_date: date) -> RunContext:
    return RunContext(
        fetcher=fetcher,
        ref_date_ist=ref_date,
        now_utc_iso="2027-06-01T02:47:00Z",
        http_cfg={"max_detail_pages_per_source": 10, "max_pdfs_per_run": 10, "max_pdf_bytes": 5_000_000},
        applied_ids=set(),
    )


def test_isro_current_handles_sac_advtnum_class_quirk_and_stale_open_badge(base_profile, ref_date):
    html = (FIXTURES_DIR / "isro_current_sample.html").read_text(encoding="utf-8")
    detail = (FIXTURES_DIR / "isro_detail_ece.html").read_text(encoding="utf-8")
    pdf = make_pdf_bytes(
        [
            "ADVT NO. SAC:01:2027\n"
            "Post Code 02 - Scientist/Engineer 'SC' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering with minimum 65% marks.\n"
            "Vacancies: 4\n"
            "Selection Process: Written test (CBT).\n"
        ]
    )
    fetcher = FakeFetcher(
        {
            "https://www.isro.gov.in/CurrentOpportunities.html": html,
            "https://www.isro.gov.in/SACRecruitment2027_1.html": detail,
            "https://www.isro.gov.in/media_isro/pdf/SAC_01_2027_Detailed.pdf": pdf,
            "https://www.isro.gov.in/ICRB_Recruitment13.html": detail.replace("SAC:01:2027", "ISRO:ICRB:03(EMC):2026").replace("June 12, 2027", "September 16, 2026"),
        }
    )
    out = run_isro_current(
        {"id": "isro_current", "url": "https://www.isro.gov.in/CurrentOpportunities.html", "lookback_days_for_details": 365, "fetch_pdfs": True},
        _ctx(fetcher, ref_date),
    )
    assert out.health.status == SOURCE_OK
    sac_pc2 = [p for p in out.posts if p.canonical_id == "SAC|SAC:01:2027|PC-02"]
    assert len(sac_pc2) == 1
    assert sac_pc2[0].opening_date == "2027-05-20"
    assert sac_pc2[0].closing_date == "2027-06-12"
    assert sac_pc2[0].vacancies == 4

    # Expired ICRB post must be marked CLOSED despite stale "Open" badge!
    icrb = [p for p in out.posts if p.ad_number_norm == "ISRO:ICRB:03(EMC):2026"][0]
    evaluate_post(icrb, base_profile, set(), ref_date_ist=ref_date)
    assert icrb.lifecycle_phase == PHASE_CLOSED
    assert icrb.decision == "skip"


def test_isro_careers_parses_notices_and_results(ref_date):
    html = (FIXTURES_DIR / "isro_careers_sample.html").read_text(encoding="utf-8")
    detail = (FIXTURES_DIR / "isro_detail_ece.html").read_text(encoding="utf-8")
    fetcher = FakeFetcher(
        {
            "https://www.isro.gov.in/Careers.html": html,
            "https://www.isro.gov.in/SACRecruitment2027_1.html": detail,
        }
    )
    out = run_isro_careers(
        {"id": "isro_careers", "url": "https://www.isro.gov.in/Careers.html", "lookback_days_for_details": 365, "fetch_pdfs": False},
        _ctx(fetcher, ref_date),
    )
    assert out.health.status == SOURCE_OK
    assert out.health.item_count == 2
    assert any(p.issuing_body == "SAC" and p.ad_number_norm == "SAC:01:2027" for p in out.posts)
    res_post = [p for p in out.posts if p.issuing_body == "ISTRAC"][0]
    assert res_post.notice_type == "result"


def test_sac_careers_encodes_pdf_spaces_and_expands_posts(ref_date):
    html = (FIXTURES_DIR / "sac_careers_sample.html").read_text(encoding="utf-8")
    pdf = make_pdf_bytes(
        [
            "ADVT NO. SAC:01:2027\n"
            "Opening Date: 20.05.2027\n"
            "Last Date: 12.06.2027\n"
            "Post Code 01 - Scientist/Engineer 'SC' (Mechanical)\n"
            "Essential Qualification: B.E./B.Tech in Mechanical Engineering.\n"
            "Vacancies: 2\n"
            "Post Code 02 - Scientist/Engineer 'SC' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering.\n"
            "Vacancies: 5\n"
            "Selection: Computer Based Test.\n"
        ]
    )
    app_pdf = make_pdf_bytes(
        [
            "ADVT NO. SAC:03:2027\n"
            "Graduate Apprentices in Electronics & Communication.\n"
            "Last Date: 25.06.2027\n"
        ]
    )
    fetcher = FakeFetcher(
        {
            "https://www.sac.gov.in/careers": html,
            "https://www.sac.gov.in/file/career/Detailed Advt SAC 01 2027.pdf": pdf,
            "https://www.sac.gov.in/file/career/Detailed Advertisement Apprentices FY 2027-28.pdf": app_pdf,
        }
    )
    out = run_sac_careers(
        {"id": "sac_careers", "url": "https://www.sac.gov.in/careers", "lookback_days_for_details": 365, "fetch_pdfs": True},
        _ctx(fetcher, ref_date),
    )
    assert out.health.status == SOURCE_OK
    assert normalize_url("https://www.sac.gov.in/file/career/Detailed Advt SAC 01 2027.pdf") in fetcher.calls
    assert any(p.canonical_id == "SAC|SAC:01:2027|PC-01" for p in out.posts)
    assert any(p.canonical_id == "SAC|SAC:01:2027|PC-02" for p in out.posts)


def test_sac_portal_separates_regular_and_apprenticeship(ref_date):
    html = (FIXTURES_DIR / "sac_portal_sample.html").read_text(encoding="utf-8")
    fetcher = FakeFetcher({"https://careers.sac.gov.in/": html})
    out = run_sac_portal({"id": "sac_portal", "url": "https://careers.sac.gov.in/"}, _ctx(fetcher, ref_date))
    assert out.health.status == SOURCE_OK
    by_ad = {p.ad_number_norm: p for p in out.posts}
    assert by_ad["SAC:01:2027"].category == "regular"
    assert by_ad["SAC:03:2027"].category == "apprenticeship"
    assert by_ad["SAC:01:2027"].apply_url == "https://careers.sac.gov.in/apply/sac012027"


def test_sac_portal_timeout_and_empty_dom(ref_date):
    timeout_fetcher = FakeFetcher(
        {
            "https://careers.sac.gov.in/": FetchResult(
                url="https://careers.sac.gov.in/",
                final_url="https://careers.sac.gov.in/",
                status_code=None,
                content=b"",
                content_type="",
                error="ConnectTimeout",
                unverified=True,
            )
        }
    )
    out = run_sac_portal({"id": "sac_portal", "url": "https://careers.sac.gov.in/"}, _ctx(timeout_fetcher, ref_date))
    assert out.health.status == SOURCE_UNVERIFIED
    assert out.health.preserved_previous is True

    empty_fetcher = FakeFetcher({"https://careers.sac.gov.in/": (FIXTURES_DIR / "empty_or_blocked.html").read_text(encoding="utf-8")})
    out2 = run_sac_portal({"id": "sac_portal", "url": "https://careers.sac.gov.in/"}, _ctx(empty_fetcher, ref_date))
    assert out2.health.status == SOURCE_EMPTY
    assert out2.health.preserved_previous is True


def test_isro_current_multi_row_container_and_sac_multiple_text_justify(ref_date):
    """Regression tests for real 2026-12-29 DOM quirks discovered during live preview."""
    multi_row_html = """
    <div class="tab-pane" id="tab-1">
      <div class="row">
        <div class="themed-grid-col">Slno</div><div class="themed-grid-col">Post</div>
        <div class="themed-grid-col">Advertisement Number</div><div class="themed-grid-col">Opening Date</div>
        <div class="themed-grid-col">Last Date of Submission</div><div class="themed-grid-col">More Details</div>
      </div>
      <div class="row list">
        <div class="subthemed-grid-col">1</div><div class="subthemed-grid-col">Post Alpha</div>
        <div class="subthemed-grid-col">ISRO:ICRB:01(A-JPA):2026</div><div class="subthemed-grid-col">July 27, 2026</div>
        <div class="subthemed-grid-col">August 20, 2026</div><div class="subthemed-grid-col"><a href="a.html">V</a></div>
        <div class="subthemed-grid-col">2</div><div class="subthemed-grid-col">Scientist/Engineer 'SC'</div>
        <div class="subthemed-grid-col">ISRO:ICRB:03(EMC):2026</div><div class="subthemed-grid-col">August 27, 2026</div>
        <div class="subthemed-grid-col">September 16, 2026</div><div class="subthemed-grid-col"><a href="b.html">V</a></div>
      </div>
    </div>
    """
    fetcher = FakeFetcher({"https://www.isro.gov.in/CurrentOpportunities.html": multi_row_html})
    out = run_isro_current(
        {"id": "isro_current", "url": "https://www.isro.gov.in/CurrentOpportunities.html", "lookback_days_for_details": 0, "fetch_pdfs": False},
        _ctx(fetcher, ref_date),
    )
    assert out.health.item_count == 2
    assert {p.ad_number_norm for p in out.posts} == {"ISRO:ICRB:01(A-JPA):2026", "ISRO:ICRB:03(EMC):2026"}

    sac_quirk_html = """
    <div class="text-justify"></div>
    <div class="text-justify">
      <p><a href="/file/career/First%20Notice.pdf">"ADVT NO. SAC:01:2027 dated 20.05.2027 (Scientist/Engineer SC Electronics)"</a>
      <p><a href="/file/career/Second%20Notice.pdf">"ADVT NO. SAC:02:2027 dated 21.05.2027 (Scientist/Engineer SC Mechanical)"</a>
    </div>
    """
    sf = FakeFetcher({"https://www.sac.gov.in/careers": sac_quirk_html})
    sout = run_sac_careers(
        {"id": "sac_careers", "url": "https://www.sac.gov.in/careers", "lookback_days_for_details": 0, "fetch_pdfs": False},
        _ctx(sf, ref_date),
    )
    assert sout.health.status == SOURCE_OK
    assert sout.health.item_count == 2
    assert {p.ad_number_norm for p in sout.posts} == {"SAC:01:2027", "SAC:02:2027"}
