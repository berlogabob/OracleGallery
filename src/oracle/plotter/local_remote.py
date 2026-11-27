"""The sheet daemon's remote when Firebase is unavailable: local idle symbols only."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from nejedraw_common.models import PlotJobLease, PlotStatus
from oracle.firebase.repository import FirebaseRemoteRepository


class LocalOnlyPlotterRemote(FirebaseRemoteRepository):
    def __init__(self) -> None:
        pass

    def claim_next_plot_job(
        self,
        consumer_id: str,
        *,
        run_started_at: datetime | None = None,
        allowed_origins: set[str] | list[str] | tuple[str, ...] | None = None,
    ) -> PlotJobLease | None:
        return None

    def requeue_stale_plot_jobs(self, *, stale_after: timedelta, now: datetime | None = None) -> list[str]:
        # No Firestore behind this stand-in, so there is nothing to recover.
        return []

    def update_plot_job(
        self,
        session_id: str,
        status: PlotStatus,
        *,
        sheet_id: str = "",
        sheet_index: int | None = None,
        error: str = "",
    ) -> None:
        return None

    def download_asset(self, storage_path: str, destination: Path) -> None:
        raise RuntimeError("Local-only plotter remote cannot download Firebase assets")
