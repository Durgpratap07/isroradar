"""Tests for failed delivery retries, ambiguous sends, broken sources, token redaction, and test-alert."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import requests

from isro_radar.http_client import FetchResult, redact_secrets
from isro_radar.models import SOURCE_EMPTY, SOURCE_UNVERIFIED
from isro_radar.runner import run_baseline, run_preview, run_scan, run_test_alert
from isro_radar.state import load_state
from isro_radar.telegram import DELIVERY_AMBIGUOUS, DELIVERY_CONFIRMED_FAILED, DELIVERY_CONFIRMED_SENT, DeliveryResult, TelegramClient
from tests.conftest import FIXTURES_DIR, FakeFetcher, make_pdf_bytes


def _fetcher_with_deadline(closing_human: str, *, sac_broken: bool = False, isro_empty: bool = False) -> FakeFetcher:
    pdf = make_pdf_bytes(
        [
            "ADVT NO. SAC:01:2027\n"
            "Opening Date: 20.05.2027\n"
            f"Last Date: {closing_human}\n"
            "Post Code 02 - Scientist/Engineer 'SC' (Electronics & Communication)\n"
            "Essential Qualification: B.E./B.Tech in Electronics & Communication Engineering.\n"
        ]
    )
    detail_file = "isro_detail_extended.html" if "19" in closing_human else "isro_detail_ece.html"
    sac_resp = (
        FetchResult(
            url="https://www.sac.gov.in/careers",
            final_url="https://www.sac.gov.in/careers",
            status_code=403,
            content=b"",
            content_type="",
            error="HTTP 403 blocked",
            unverified=True,
        )
        if sac_broken
        else (FIXTURES_DIR / "sac_careers_sample.html").read_text(encoding="utf-8")
    )
    isro_resp = (
        (FIXTURES_DIR / "empty_or_blocked.html").read_text(encoding="utf-8")
        if isro_empty
        else (FIXTURES_DIR / "isro_current_sample.html").read_text(encoding="utf-8")
    )
    return FakeFetcher(
        {
            "https://www.isro.gov.in/CurrentOpportunities.html": isro_resp,
            "https://www.isro.gov.in/Careers.html": (FIXTURES_DIR / "isro_careers_sample.html").read_text(encoding="utf-8"),
            "https://www.isro.gov.in/SACRecruitment2027_1.html": (FIXTURES_DIR / detail_file).read_text(encoding="utf-8"),
            "https://www.isro.gov.in/media_isro/pdf/SAC_01_2027_Detailed.pdf": pdf,
            "https://www.sac.gov.in/careers": sac_resp,
            "https://www.sac.gov.in/file/career/Detailed Advt SAC 01 2027.pdf": pdf,
            "https://careers.sac.gov.in/": (FIXTURES_DIR / "sac_portal_sample.html").read_text(encoding="utf-8"),
        }
    )


def test_confirmed_failure_retried_and_ambiguous_send_flagged_without_resend(tmp_path: Path, base_sources, base_profile, ref_date, ref_dt):
    state_path = tmp_path / "state.json"
    f1 = _fetcher_with_deadline("12 June 2027")
    prev = run_preview(base_sources, base_profile, set(), fetcher=f1, ref_date_ist=ref_date, now_dt=ref_dt)
    run_baseline(base_sources, base_profile, set(), state_path=state_path, preview_fingerprint=prev.preview_fingerprint, fetcher=f1, ref_date_ist=ref_date, now_dt=ref_dt)

    # Deadline extends -> 1 event queued; Telegram returns confirmed failure (HTTP 500)
    f2 = _fetcher_with_deadline("19 June 2027")
    tg = MagicMock(spec=TelegramClient)
    tg.send_event.return_value = DeliveryResult(status=DELIVERY_CONFIRMED_FAILED, error="Telegram HTTP 500")
    s1 = run_scan(base_sources, base_profile, set(), state_path=state_path, fetcher=f2, telegram_client=tg, ref_date_ist=ref_date, now_dt=ref_dt)
    assert s1.events_queued == 1
    assert s1.events_sent == 0
    assert s1.events_pending == 1
    assert len(load_state(state_path).pending_events) == 1

    # Retry succeeds -> moved to sent_events
    tg.send_event.return_value = DeliveryResult(status=DELIVERY_CONFIRMED_SENT, message_id=42)
    s2 = run_scan(base_sources, base_profile, set(), state_path=state_path, fetcher=f2, telegram_client=tg, ref_date_ist=ref_date, now_dt=ref_dt)
    assert s2.events_sent == 1
    assert s2.events_pending == 0
    assert len(load_state(state_path).sent_events) == 1

    # Third scan with another deadline extension -> ReadTimeout (AMBIGUOUS)
    f3 = _fetcher_with_deadline("26 June 2027")
    tg.send_event.reset_mock()
    tg.send_event.return_value = DeliveryResult(status=DELIVERY_AMBIGUOUS, error="ReadTimeout")
    s3 = run_scan(base_sources, base_profile, set(), state_path=state_path, fetcher=f3, telegram_client=tg, ref_date_ist=ref_date, now_dt=ref_dt)
    assert s3.events_ambiguous == 1
    assert s3.events_pending == 0

    # Fourth scan MUST NOT blindly resend ambiguous event!
    tg.send_event.reset_mock()
    s4 = run_scan(base_sources, base_profile, set(), state_path=state_path, fetcher=f3, telegram_client=tg, ref_date_ist=ref_date, now_dt=ref_dt)
    assert tg.send_event.call_count == 0
    assert s4.events_ambiguous == 1


def test_broken_and_empty_sources_preserve_previous_data(tmp_path: Path, base_sources, base_profile, ref_date, ref_dt):
    state_path = tmp_path / "state.json"
    f1 = _fetcher_with_deadline("12 June 2027")
    prev = run_preview(base_sources, base_profile, set(), fetcher=f1, ref_date_ist=ref_date, now_dt=ref_dt)
    run_baseline(base_sources, base_profile, set(), state_path=state_path, preview_fingerprint=prev.preview_fingerprint, fetcher=f1, ref_date_ist=ref_date, now_dt=ref_dt)
    before_count = len(load_state(state_path).posts)

    # Now SAC returns 403 and ISRO CurrentOpportunities returns empty DOM
    f_broken = _fetcher_with_deadline("12 June 2027", sac_broken=True, isro_empty=True)
    res = run_scan(base_sources, base_profile, set(), state_path=state_path, fetcher=f_broken, ref_date_ist=ref_date, now_dt=ref_dt)
    assert res.exit_code == 0
    assert res.events_queued == 0
    after = load_state(state_path)
    assert len(after.posts) >= before_count
    assert after.sources["sac_careers"].status == SOURCE_UNVERIFIED
    assert after.sources["isro_current"].status == SOURCE_EMPTY
    assert after.sources["sac_portal"].status == "ok"


def test_telegram_client_token_redaction_and_test_alert_no_state_change():
    fake_token = "123456789:ABCDEFGHijklmnopqrstuvwxyz_1234567"
    assert fake_token not in redact_secrets(f"Error calling https://api.telegram.org/bot{fake_token}/sendMessage")

    sess = MagicMock(spec=requests.Session)
    sess.post.side_effect = requests.ReadTimeout(f"timeout on https://api.telegram.org/bot{fake_token}/sendMessage")
    client = TelegramClient(fake_token, "99999", session=sess)
    res = run_test_alert(client)
    assert res.state_changed is False
    assert fake_token not in res.report_markdown
    assert res.events_ambiguous == 1

    sess.post.side_effect = None
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {"ok": True, "result": {"message_id": 77}}
    sess.post.return_value = ok_resp
    res_ok = run_test_alert(client)
    assert res_ok.exit_code == 0
    assert res_ok.state_changed is False
    assert res_ok.events_sent == 1
