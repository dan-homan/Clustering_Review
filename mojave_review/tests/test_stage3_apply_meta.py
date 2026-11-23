"""mojave-apply --stage3-meta bookkeeping: archive considered submissions,
append the ledger entry (with {{BACKUP_REF}} resolved), and set Status."""

from __future__ import annotations

import json

from mojave_review.cli.apply import _apply_stage3_meta
from mojave_review.notes import notes_dir_for, read_note, get_section, get_status


def test_stage3_meta_archives_and_writes_ledger(tmp_path):
    recs = tmp_path / "recommendations"
    source = "0003-066u_1994.00-2026.00"
    sub = recs / source / "submitted"
    sub.mkdir(parents=True)
    (sub / "alice.json").write_text("{}")
    (sub / "bob.json").write_text("{}")

    meta = recs / source / "stage3" / "aggregated.stage3.json"
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({
        "considered_slugs": ["alice", "bob"],
        "ledger_entry": "### 2026-06-10 — Stage 3 reconciliation (run 2, "
                        "applied by Dan) — {{BACKUP_REF}}\nConsidered: alice, bob",
        "status": "Stage 3 done · applied 2026-06-10",
        "date": "2026-06-10",
    }))

    _apply_stage3_meta(meta, recs, source,
                       backup_ref="backups/backup_007",
                       fallback_date="2026-06-10")

    # considered submissions moved out of submitted/
    assert not (sub / "alice.json").exists()
    assert (recs / source / "considered" / "2026-06-10" / "alice.json").is_file()
    assert (recs / source / "considered" / "2026-06-10" / "bob.json").is_file()

    # ledger entry appended with the placeholder resolved; status set
    md = read_note(notes_dir_for(recs), source)
    ledger = get_section(md, "ledger")
    assert "Stage 3 reconciliation (run 2" in ledger
    assert "backups/backup_007" in ledger
    assert "{{BACKUP_REF}}" not in ledger
    assert get_status(md) == "Stage 3 done · applied 2026-06-10"


def test_stage3_meta_clears_the_aggregation_drafts(tmp_path):
    """Concluding the round drops every admin's in-progress draft, so the next
    round's panel opens clean instead of pre-filled with this round's picks.
    This is the commit point of the cut-n-paste path — the app deliberately
    does NOT clear them when it generates the command, so an admin who never
    runs it keeps their work."""
    from mojave_review.recommendations.stage3_draft import (
        Stage3Draft, draft_path, save_draft,
    )

    recs = tmp_path / "recommendations"
    source = "0003-066u_1994.00-2026.00"
    sub = recs / source / "submitted"
    sub.mkdir(parents=True)
    (sub / "alice.json").write_text("{}")

    save_draft(recs, Stage3Draft(source=source, admin="Dan Homan",
                                 accepted_edit_keys=["k1"]))
    save_draft(recs, Stage3Draft(source=source, admin="Other Admin",
                                 robustness_reasons={"3": "keep"}))
    staged = recs / source / "stage3" / "aggregated.json"
    staged.write_text("{}")

    meta = recs / source / "stage3" / "aggregated.stage3.json"
    meta.write_text(json.dumps({
        "considered_slugs": ["alice"],
        "ledger_entry": "### 2026-06-10 — Stage 3 reconciliation (run 1) — "
                        "{{BACKUP_REF}}",
        "status": "Stage 3 done · applied 2026-06-10",
        "date": "2026-06-10",
    }))

    _apply_stage3_meta(meta, recs, source,
                       backup_ref="backups/backup_007",
                       fallback_date="2026-06-10")

    assert not draft_path(recs, source, "Dan Homan").exists()
    assert not draft_path(recs, source, "Other Admin").exists()
    assert staged.is_file(), "the staged aggregated rec is not a draft"
