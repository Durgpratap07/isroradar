"""Adapter registry."""

from __future__ import annotations

from typing import Callable

from isro_radar.adapters.base import AdapterOutput, RunContext
from isro_radar.adapters.isro_careers import run_isro_careers
from isro_radar.adapters.isro_current import run_isro_current
from isro_radar.adapters.sac_careers import run_sac_careers
from isro_radar.adapters.sac_portal import run_sac_portal

ADAPTER_REGISTRY: dict[str, Callable[[dict, RunContext], AdapterOutput]] = {
    "isro_current": run_isro_current,
    "isro_careers": run_isro_careers,
    "sac_careers": run_sac_careers,
    "sac_portal": run_sac_portal,
}
