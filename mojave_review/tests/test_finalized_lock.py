"""A finalized source is closed to reviewer recommendations.

Stage 3 applied means the source is done; it is not revisited unless there's a
strong reason agreed beforehand, which is the admin's call. Before this was
enforced, 49 late submissions accumulated on 42 finalized sources — some
reviewers reviewing a source without realising it had been finalized, some
recording telecon notes that no Stage-3 round would ever see. Reviewer decision
2026-12-08.
"""
from pathlib import Path

import pytest

from mojave_review.recommendations.store import (
    LOCKED_PHASES, lock_reason, recommendations_locked, source_phase,
)

_STATUS = {
    "stage1": "Stage 1 still needs review",
    "stage2": "Stage 1 done",
    "open": "Stage 2 done",
    "final": "Stage 3 done · applied 2026-12-01",
}


def _project(tmp_path: Path, source: str, status: str) -> Path:
    """A minimal project: ``recommendations/`` beside ``notes/``."""
    recs = tmp_path / "recommendations"
    (recs / source).mkdir(parents=True)
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / f"{source}.md").write_text(
        f"# {source}\n\nStatus: {status}\n")
    return recs


@pytest.mark.parametrize("phase", sorted(_STATUS))
def test_only_an_open_source_accepts_reviewer_recommendations(tmp_path, phase):
    recs = _project(tmp_path, "0003-066u", _STATUS[phase])
    assert source_phase(recs, "0003-066u") == phase
    assert recommendations_locked(recs, "0003-066u", admin=False) == (
        phase != "open")


def test_a_finalized_source_is_locked_for_reviewers():
    assert "final" in LOCKED_PHASES


@pytest.mark.parametrize("phase", sorted(_STATUS))
def test_admin_is_never_locked(tmp_path, phase):
    """Reopening a finalized source is the admin's call, and they still drive
    Stage 2 / Stage 3 on everything else."""
    recs = _project(tmp_path, "0003-066u", _STATUS[phase])
    assert not recommendations_locked(recs, "0003-066u", admin=True)
    assert lock_reason(recs, "0003-066u", admin=True) == ""


def test_a_locked_panel_always_states_a_reason(tmp_path):
    """A dimmed panel with no explanation reads as a bug."""
    for phase, status in _STATUS.items():
        recs = _project(tmp_path / phase, "0003-066u", status)
        reason = lock_reason(recs, "0003-066u", admin=False)
        if phase == "open":
            assert reason == ""
        else:
            assert reason, f"{phase} locks the panel but gives no reason"
            assert "🔒" in reason
    # The two cases read differently: "not open yet" vs "closed again".
    final = _project(tmp_path / "f2", "0003-066u", _STATUS["final"])
    stage2 = _project(tmp_path / "s2", "0003-066u", _STATUS["stage2"])
    assert "finalized" in lock_reason(final, "0003-066u", admin=False)
    assert "yet" in lock_reason(stage2, "0003-066u", admin=False)


def test_a_missing_or_odd_status_stays_editable(tmp_path):
    """``source_phase`` falls back to ``open`` on unknown status text, so a
    source with odd notes isn't accidentally locked out of review."""
    recs = _project(tmp_path, "0003-066u", "something nobody parses")
    assert not recommendations_locked(recs, "0003-066u", admin=False)
