"""Persist an admin's *in-progress* Stage-3 aggregation decisions.

The aggregation panel (``ui/aggregation.py``) rebuilds its rows from scratch
whenever the source changes, ↻ Reload is clicked or a new submission lands, so
every pick made in it used to live only in the rendered components: switching
model/source — or just reloading — silently reset the whole panel. This module
gives those picks a home on disk::

    <recommendations_dir>/<source>/stage3/draft_<admin_slug>.json

beside the ``aggregated.json`` the apply step already stages, and under
``recommendations/`` so it rides the normal server sync. One file per admin, so
two admins working the same source don't clobber each other.

A draft is deliberately NOT invalidated when the underlying model or the set of
submissions changes — stale keys (a cluster nobody votes on any more, an edit
that vanished) are simply ignored when the view is re-rendered, and the rest of
the admin's work survives. The one thing that clears it is the Stage-3
conclusion itself: ``delete_drafts`` is called by the in-app "no changes"
finalize and by ``mojave-apply --stage3-meta`` (the commit point of the
cut-n-paste path), so the next round opens clean instead of pre-filled with the
previous round's decisions.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .store import reviewer_slug


SCHEMA_VERSION = 1


def stage3_dir(recommendations_dir: Path, source: str) -> Path:
    return recommendations_dir / source / "stage3"


def draft_path(recommendations_dir: Path, source: str, admin: str) -> Path:
    return stage3_dir(recommendations_dir, source) / f"draft_{reviewer_slug(admin)}.json"


@dataclass
class Stage3Draft:
    """In-progress aggregation decisions for one (source, admin).

    ``robustness_finals`` holds the dropdown's raw string values (``"robust"`` /
    ``"non-robust"`` / ``""``) keyed by cluster id as a string, rather than the
    parsed booleans ``_collect_decisions`` produces: the panel needs to restore
    the *widget* state, and ``""`` ("no decision") is a real choice that a
    bool-or-None mapping would lose on the way back in.
    """

    source: str = ""
    admin: str = ""
    updated_at: str = ""
    robustness_finals: dict[str, str] = field(default_factory=dict)
    robustness_reasons: dict[str, str] = field(default_factory=dict)
    accepted_edit_keys: list[str] = field(default_factory=list)
    edit_reasons: dict[str, str] = field(default_factory=dict)
    note_text: str = ""

    def is_empty(self) -> bool:
        """True when there is nothing worth keeping on disk.

        Blank reasons / note and ``""`` finals are the defaults a freshly built
        panel renders, so a draft made only of those carries no information.
        """
        return not (
            any(v for v in self.robustness_finals.values())
            or any(v.strip() for v in self.robustness_reasons.values())
            or self.accepted_edit_keys
            or any(v.strip() for v in self.edit_reasons.values())
            or self.note_text.strip()
        )

    def to_dict(self) -> dict:
        return {
            "version": SCHEMA_VERSION,
            "source": self.source,
            "admin": self.admin,
            "updated_at": self.updated_at,
            "robustness_finals": dict(self.robustness_finals),
            "robustness_reasons": dict(self.robustness_reasons),
            "accepted_edit_keys": list(self.accepted_edit_keys),
            "edit_reasons": dict(self.edit_reasons),
            "note_text": self.note_text,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Stage3Draft":
        def _strmap(key: str) -> dict[str, str]:
            raw = data.get(key) or {}
            if not isinstance(raw, dict):
                return {}
            return {str(k): ("" if v is None else str(v)) for k, v in raw.items()}

        keys = data.get("accepted_edit_keys") or []
        return cls(
            source=str(data.get("source") or ""),
            admin=str(data.get("admin") or ""),
            updated_at=str(data.get("updated_at") or ""),
            robustness_finals=_strmap("robustness_finals"),
            robustness_reasons=_strmap("robustness_reasons"),
            accepted_edit_keys=[str(k) for k in keys] if isinstance(keys, list) else [],
            edit_reasons=_strmap("edit_reasons"),
            note_text=str(data.get("note_text") or ""),
        )

    def touch(self) -> None:
        self.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_draft(recommendations_dir: Path, source: str, admin: str) -> Stage3Draft:
    """The admin's saved draft for the source, or a fresh empty one.

    A corrupt file reads as empty rather than raising — a draft is a
    convenience, and failing the whole panel render over it would be worse than
    losing it.
    """
    p = draft_path(recommendations_dir, source, admin)
    if not p.is_file():
        return Stage3Draft(source=source, admin=admin)
    try:
        with p.open() as f:
            return Stage3Draft.from_dict(json.load(f))
    except (OSError, ValueError):
        return Stage3Draft(source=source, admin=admin)


def save_draft(recommendations_dir: Path, draft: Stage3Draft) -> Path | None:
    """Write atomically (temp file + rename). Returns the path, or None when the
    draft was empty — an empty draft deletes any existing file instead of
    writing a no-op one, so clearing the panel really does clear it (and so the
    autosave can't resurrect a file the conclusion just removed)."""
    p = draft_path(recommendations_dir, draft.source, draft.admin)
    if draft.is_empty():
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        return None
    draft.touch()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(draft.to_dict(), indent=2)
    fd, tmp_path = tempfile.mkstemp(prefix=p.name + ".", dir=str(p.parent), suffix=".part")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(payload)
        os.replace(tmp_path, p)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass
        raise
    return p


def delete_drafts(recommendations_dir: Path, source: str) -> list[Path]:
    """Remove EVERY admin's Stage-3 draft for the source (the round is over).

    Returns the paths removed. Missing directory / files are not an error.
    """
    removed: list[Path] = []
    d = stage3_dir(recommendations_dir, source)
    if not d.is_dir():
        return removed
    for p in sorted(d.glob("draft_*.json")):
        try:
            p.unlink()
            removed.append(p)
        except OSError:
            pass
    return removed
