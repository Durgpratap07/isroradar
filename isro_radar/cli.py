"""CLI entrypoint for isro-radar."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from isro_radar.runner import (
    load_json_config,
    run_baseline,
    run_preview,
    run_scan,
    run_test_alert,
)
from isro_radar.telegram import TelegramClient


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="isro-radar",
        description="Private ISRO and SAC recruitment monitor (preview, test-alert, baseline, scan).",
    )
    p.add_argument("mode", choices=["preview", "test-alert", "baseline", "scan"])
    p.add_argument("--sources", type=Path, default=Path("config/sources.json"))
    p.add_argument("--profile", type=Path, default=Path("config/profile.json"))
    p.add_argument("--applied", type=Path, default=Path("config/applied_posts.json"))
    p.add_argument("--state-path", type=Path, default=Path("state/state.json"))
    p.add_argument("--next-state-path", type=Path, default=None)
    p.add_argument("--report-path", type=Path, default=None)
    p.add_argument("--github-output", type=Path, default=None)
    p.add_argument("--preview-fingerprint", type=str, default=None)
    p.add_argument("--allow-rebaseline", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="In scan mode, compute diff without sending or writing state.")
    return p


def _build_telegram_client() -> TelegramClient | None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return None
    return TelegramClient(token=token, chat_id=chat_id)


def _write_github_output(path: Path | None, key: str, value: str) -> None:
    target = path or (Path(os.environ["GITHUB_OUTPUT"]) if os.environ.get("GITHUB_OUTPUT") else None)
    if target is None:
        return
    with target.open("a", encoding="utf-8") as fh:
        fh.write(f"{key}={value}\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.mode == "test-alert":
        result = run_test_alert(_build_telegram_client())
    else:
        sources_cfg = load_json_config(args.sources)
        profile_cfg = load_json_config(args.profile)
        applied_cfg = load_json_config(args.applied) if args.applied.exists() else {}
        applied_ids = {str(x) for x in (applied_cfg.get("applied_post_ids") or [])}

        if args.mode == "preview":
            result = run_preview(sources_cfg, profile_cfg, applied_ids)
        elif args.mode == "baseline":
            result = run_baseline(
                sources_cfg,
                profile_cfg,
                applied_ids,
                state_path=args.state_path,
                next_state_path=args.next_state_path,
                preview_fingerprint=args.preview_fingerprint,
                allow_rebaseline=args.allow_rebaseline,
            )
        else:
            result = run_scan(
                sources_cfg,
                profile_cfg,
                applied_ids,
                state_path=args.state_path,
                next_state_path=args.next_state_path,
                telegram_client=None if args.dry_run else _build_telegram_client(),
                dry_run=args.dry_run,
            )

    if args.report_path:
        args.report_path.parent.mkdir(parents=True, exist_ok=True)
        args.report_path.write_text(result.report_markdown, encoding="utf-8")

    summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_env:
        with Path(summary_env).open("a", encoding="utf-8") as fh:
            fh.write(result.report_markdown + "\n")

    _write_github_output(args.github_output, "state_changed", "true" if result.state_changed else "false")
    if result.preview_fingerprint:
        _write_github_output(args.github_output, "preview_fingerprint", result.preview_fingerprint)

    # Ensure UTF-8 safe printing on Windows PowerShell consoles
    try:
        sys.stdout.write(result.report_markdown)
        if not result.report_markdown.endswith("\n"):
            sys.stdout.write("\n")
    except UnicodeEncodeError:
        sys.stdout.buffer.write((result.report_markdown + "\n").encode("utf-8", errors="replace"))

    return result.exit_code
