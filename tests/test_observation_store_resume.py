from __future__ import annotations

import stat
from pathlib import Path

from brain.tools.observation_store import ObservationStore


def test_observation_store_recovers_sequence_and_refs(tmp_path: Path) -> None:
    root = tmp_path / "observations"
    first = ObservationStore(root_dir=root)
    ref = first.store("web_fetch", "x" * 4000, summary="large")
    assert ref.obs_id == "obs_001"
    assert stat.S_IMODE(ref.file_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(root.stat().st_mode) == 0o700

    resumed = ObservationStore(root_dir=root)
    second = resumed.store("web_fetch", "y" * 4000)
    assert second.obs_id == "obs_002"
    assert ref.file_path.exists()
    assert resumed.get_ref("obs_001").total_chars == 4000


def test_observation_store_checkpoint_sequence_never_reuses_ids(tmp_path: Path) -> None:
    root = tmp_path / "observations"
    store = ObservationStore(root_dir=root)
    store.restore_seq(41)
    ref = store.store("shell_exec", "output")
    assert ref.obs_id == "obs_042"
