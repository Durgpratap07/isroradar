"""State persistence, atomic writes, corruption protection, and baseline guards."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from isro_radar.models import MonitorState


class MissingStateError(RuntimeError):
    """Raised when scan mode is executed without an initialized baseline state.json."""


class CorruptStateError(RuntimeError):
    """Raised when state.json cannot be parsed or fails schema validation."""


def load_state(path: Path) -> MonitorState:
    if not path.exists():
        raise MissingStateError(
            f"State file not found at {path}. Refusing to run scan without a baseline. "
            "Run 'preview' first, inspect matches, then run 'baseline --preview-fingerprint <fp>'."
        )
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return MonitorState.from_dict(data)
    except Exception as exc:
        raise CorruptStateError(
            f"State file at {path} is corrupt or invalid ({type(exc).__name__}: {exc}). "
            "Refusing to overwrite it automatically. Restore the last valid commit from the 'monitor-state' branch."
        ) from exc


def save_state_atomic(path: Path, state: MonitorState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".state_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
