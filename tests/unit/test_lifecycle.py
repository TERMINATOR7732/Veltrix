"""Unit Tests for Lifecycle, PID Lock Handling, and Stale Recovery (SCN-P07-2-003)."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from veltrix_daemon.lifecycle import acquire_pid_lock, release_pid_lock


def test_pid_lock_acquisition_and_release(tmp_path: Path) -> None:
    """Verify clean acquisition and release of PID lock."""
    pid_file = tmp_path / "daemon.pid"
    acquire_pid_lock(pid_file)

    assert pid_file.exists()
    assert pid_file.read_text(encoding="utf-8").strip() == str(os.getpid())

    release_pid_lock(pid_file)
    assert not pid_file.exists()


def test_stale_pid_cleanup_on_cold_boot(tmp_path: Path) -> None:
    """Verify SCN-P07-2-003: Stale PID lock file cleanup when process is dead."""
    pid_file = tmp_path / "daemon.pid"
    # Write a fictitious PID that is guaranteed not to exist
    fictitious_dead_pid = 99999999
    pid_file.write_text(str(fictitious_dead_pid), encoding="utf-8")

    with patch("veltrix_daemon.lifecycle.is_pid_running", return_value=False):
        # Should detect dead PID, remove it, and write current PID
        acquire_pid_lock(pid_file)
        assert pid_file.exists()
        assert pid_file.read_text(encoding="utf-8").strip() == str(os.getpid())

    release_pid_lock(pid_file)


def test_active_pid_conflict_detection(tmp_path: Path) -> None:
    """Verify that acquiring lock when another process is actively running raises error."""
    pid_file = tmp_path / "daemon.pid"
    active_other_pid = 54321
    pid_file.write_text(str(active_other_pid), encoding="utf-8")

    with (
        patch("veltrix_daemon.lifecycle.is_pid_running", return_value=True),
        pytest.raises(RuntimeError, match="Active Veltrix process already running"),
    ):
        acquire_pid_lock(pid_file)
