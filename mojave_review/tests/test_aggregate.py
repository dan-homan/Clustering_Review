"""Unit tests for recommendations/aggregate.py (Stage-3 aggregation logic)."""

from __future__ import annotations

import pandas as pd

from mojave_review.recommendations.aggregate import (
    AggregationView, build_aggregation_view, compose_aggregated,
    default_final_robust, describe_edit, edit_key, stage3_ledger_entry,
)
from mojave_review.recommendations.apply import apply_recommendation
from mojave_review.recommendations.schema import (
    ClusterFeedback, Edit, Recommendation,
)


def _current_df():
    # clusters 0(core),1,2,3 ; robust flags as a starting model
    rows = []
    for cid, robust in [(0, True), (1, True), (2, True), (3, True)]:
        for ep in (2000.0, 2001.0, 2002.0, 2003.0, 2004.0):
            rows.append(dict(clusterID=cid, epoch=ep, robust=robust,
                             use_in_fit=True))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# default robustness vote
# ---------------------------------------------------------------------------

def test_default_majority_plus_current():
    # current=Robust(True); two reviewers say non-robust -> votes T,F,F -> False
    assert default_final_robust([False, False], True) is False
    # current=True; one says False -> tie 1-1 -> current True
    assert default_final_robust([False], True) is True
    # current=False; two say robust -> votes F,T,T -> True
    assert default_final_robust([True, True], False) is True
    # current=True; one robust one non -> T,T,F -> True
    assert default_final_robust([True, False], True) is True


# ---------------------------------------------------------------------------
# edit identity / description
# ---------------------------------------------------------------------------

def test_edit_key_collapses_identical_ignores_comment():
    a = Edit(op="change_clusterID", scope="all_epochs", from_id=3, to_id=4,
             comment="reviewer A wording")
    b = Edit(op="change_clusterID", scope="all_epochs", from_id=3, to_id=4,
             comment="reviewer B different wording")
    assert edit_key(a) == edit_key(b)
    c = Edit(op="change_clusterID", scope="all_epochs", from_id=3, to_id=5)
    assert edit_key(a) != edit_key(c)


def test_describe_edit_readable():
    assert "Re-ID 3 → 4" in describe_edit(
        Edit(op="change_clusterID", scope="all_epochs", from_id=3, to_id=4))
    assert "use_in_fit=False" in describe_edit(
        Edit(op="set_use_in_fit", scope="epoch", epoch=2003.0, value=False))


# ---------------------------------------------------------------------------
# build the view
# ---------------------------------------------------------------------------

def _recs():
    a = Recommendation(
        source="x", model="current", reviewer="alice",
        updated_at="2026-06-01T10:00:00+00:00",
        cluster_feedback={"2": ClusterFeedback(False, "merges with 1"),
                          "3": ClusterFeedback(False, "")},
        edits=[Edit(op="change_clusterID", scope="all_epochs", from_id=3,
                    to_id=4, comment="A"),
               Edit(op="set_use_in_fit", scope="epoch", epoch=2003.0,
                    value=False)],
        source_comment="looks ok overall",
    )
    b = Recommendation(
        source="x", model="current", reviewer="bob",
        updated_at="2026-06-02T11:00:00+00:00",
        cluster_feedback={"2": ClusterFeedback(False, "")},
        edits=[Edit(op="change_clusterID", scope="all_epochs", from_id=3,
                    to_id=4, comment="B")],   # same edit as alice -> collapses
    )
    return [a, b]


def test_build_view_robustness_votes_and_default():
    view = build_aggregation_view("x", _recs(), _current_df())
    assert view.reviewers == ["alice", "bob"]
    rows = {r.cid: r for r in view.robustness_rows}
    # cluster 2: alice+bob both non-robust; current robust -> votes T,F,F -> False
    assert rows[2].votes == {"alice": False, "bob": False}
    assert rows[2].default_final is False
    # cluster 3: only alice non-robust; current robust -> tie -> current True
    assert rows[3].votes == {"alice": False}
    assert rows[3].default_final is True


def test_build_view_edits_dedupe_and_order():
    view = build_aggregation_view("x", _recs(), _current_df())
    # two unique edits: the re-ID (proposed by both) and the use_in_fit (alice)
    assert len(view.edit_rows) == 2
    reid = view.edit_rows[0]
    assert reid.op == "change_clusterID"       # change_clusterID ordered first
    assert sorted(reid.proposers) == ["alice", "bob"]
    assert view.edit_rows[1].op == "set_use_in_fit"


def test_build_view_comments_collected():
    view = build_aggregation_view("x", _recs(), _current_df())
    by = {c.reviewer: c for c in view.comments}
    assert by["alice"].source_comment == "looks ok overall"
    assert (2, "merges with 1") in by["alice"].cluster_comments
    assert "bob" not in by  # bob left no comments -> omitted


# ---------------------------------------------------------------------------
# compose decisions -> Recommendation, and apply it
# ---------------------------------------------------------------------------

def test_compose_and_apply():
    view = build_aggregation_view("x", _recs(), _current_df())
    payload = view.store_payload()
    reid_key = view.edit_rows[0].key
    rec = compose_aggregated(
        "x", "admin",
        robustness_finals={2: False, 3: True},   # accept 2->non-robust; keep 3
        robustness_reasons={2: "consensus"},
        accepted_edit_keys=[reid_key],            # accept the re-ID only
        edit_reasons={reid_key: "both agreed"},
        store_payload=payload,
    )
    assert rec.cluster_feedback["2"].recommended_robust is False
    assert rec.cluster_feedback["2"].comment == "consensus"
    assert len(rec.edits) == 1 and rec.edits[0].to_id == 4
    assert rec.edits[0].comment == "both agreed"

    out = apply_recommendation(_current_df(), rec)
    # cluster 3 renamed to 4 everywhere
    assert (out["clusterID"] == 3).sum() == 0
    assert (out["clusterID"] == 4).sum() == 5
    # cluster 2 now non-robust
    assert bool(out.loc[out["clusterID"] == 2, "robust"].iloc[0]) is False


def test_compose_empty_when_nothing_decided():
    view = build_aggregation_view("x", _recs(), _current_df())
    rec = compose_aggregated(
        "x", "admin", robustness_finals={}, robustness_reasons={},
        accepted_edit_keys=[], edit_reasons={}, store_payload=view.store_payload(),
    )
    assert rec.is_empty()


def test_view_empty_no_submissions():
    view = build_aggregation_view("x", [], _current_df())
    assert view.is_empty()
    assert view.robustness_rows == [] and view.edit_rows == []


# ---------------------------------------------------------------------------
# Stage-3 ledger entry (suggested-vs-applied record)
# ---------------------------------------------------------------------------

def test_stage3_ledger_entry_records_accepted_and_rejected():
    from mojave_review.recommendations.aggregate import stage3_ledger_entry
    view = build_aggregation_view("x", _recs(), _current_df())
    reid_key = view.edit_rows[0].key
    uif_key = view.edit_rows[1].key
    md = stage3_ledger_entry(
        view,
        finals={2: False, 3: True},          # cl2 changed; cl3 kept (dissent)
        rob_reasons={2: "consensus"},
        accepted_keys=[reid_key],            # re-ID accepted; use_in_fit rejected
        edit_reasons={reid_key: "both agreed", uif_key: "looks fine"},
        applied_by="homand", date="2026-06-05", backup_ref="backup_007",
    )
    assert md.startswith("### 2026-06-05 — Stage 3 reconciliation "
                         "(run 1, applied by homand) — backup_007")
    assert "Considered: alice" in md and "bob" in md
    # cl2 changed to Non-robust, supported, with reason
    assert "cl 2 → Non-robust ✓ (changed from Robust)" in md
    assert "consensus" in md
    # cl3 kept Robust, alice's dissent recorded as ✗
    assert "cl 3 → Robust — (kept)" in md
    assert "alice suggested Non-robust ✗" in md
    # edits: re-ID accepted ✓, use_in_fit not applied ✗
    assert "✓ accepted" in md and "both agreed" in md
    assert "✗ not applied" in md


def test_archive_considered_submissions(tmp_path=None):
    import tempfile
    from pathlib import Path
    from mojave_review.recommendations.store import (
        save_submitted, archive_considered_submissions, submission_path,
    )
    d = Path(tempfile.mkdtemp())
    rd = d / "recommendations"
    for who in ("alice", "bob"):
        save_submitted(rd, Recommendation(source="0003+380u", model="current",
                                          reviewer=who, source_comment="x"))
    moved = archive_considered_submissions(
        rd, "0003+380u", ["alice", "bob"], date="2026-06-05", execute=True)
    assert len(moved) == 2
    # gone from submitted/, present under considered/<date>/
    assert not submission_path(rd, "0003+380u", "alice").is_file()
    assert (rd / "0003+380u" / "considered" / "2026-06-05" / "alice.json").is_file()
    # dry-run leaves files in place
    save_submitted(rd, Recommendation(source="0003+380u", model="current",
                                      reviewer="carol"))
    dry = archive_considered_submissions(
        rd, "0003+380u", ["carol"], date="2026-06-06", execute=False)
    assert len(dry) == 1 and submission_path(rd, "0003+380u", "carol").is_file()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("PASS: aggregate logic")


def test_stage3_ledger_entry_run_index():
    from mojave_review.recommendations.aggregate import stage3_ledger_entry
    view = build_aggregation_view("x", _recs(), _current_df())
    md = stage3_ledger_entry(
        view, finals={}, rob_reasons={}, accepted_keys=[], edit_reasons={},
        applied_by="homand", date="2026-06-12", backup_ref="backup_009",
        run_index=3,
    )
    assert md.startswith("### 2026-06-12 — Stage 3 reconciliation (run 3, "
                         "applied by homand) — backup_009")


# ---------------------------------------------------------------------------
# edit table ordering: reviewer (alphabetical), target ID, current ID
# ---------------------------------------------------------------------------

def _reid(from_id, to_id, epoch=None):
    if epoch is None:
        return Edit(op="change_clusterID", scope="all_epochs",
                    from_id=from_id, to_id=to_id)
    return Edit(op="change_clusterID", scope="single", epoch=epoch,
                from_id=from_id, to_id=to_id)


def _view_for(**by_reviewer):
    recs = [Recommendation(source="src", model="current", reviewer=rv, edits=eds)
            for rv, eds in by_reviewer.items()]
    return build_aggregation_view("src", recs, _current_df())


def _rows(view):
    return [(r.proposers[0], r.edit.get("from_id"), r.edit.get("to_id"))
            for r in view.edit_rows]


def test_edit_rows_sort_by_reviewer_then_target_then_current():
    view = _view_for(
        zoe=[_reid(9, 2), _reid(4, 1)],
        alice=[_reid(8, 5), _reid(3, 2), _reid(7, 2)],
    )
    assert _rows(view) == [
        ("alice", 3, 2),   # alice first; within alice, target 2 before 5
        ("alice", 7, 2),   # same target -> current ascending
        ("alice", 8, 5),
        ("zoe", 4, 1),     # then zoe, target 1 before 2
        ("zoe", 9, 2),
    ]


def test_use_in_fit_rows_stay_below_the_reid_rows():
    uif = Edit(op="set_use_in_fit", scope="single", epoch=2001.0,
               clusterID=3, value=False)
    view = _view_for(zoe=[uif], alice=[_reid(9, 1)])
    assert [r.op for r in view.edit_rows] == ["change_clusterID",
                                              "set_use_in_fit"]


def test_a_shared_edit_sorts_under_its_alphabetically_first_proposer():
    # Deduped rows carry several proposers; the row can only live in one
    # reviewer's block, so it lives in the first one alphabetically.
    shared = _reid(9, 1)
    view = _view_for(zoe=[shared], alice=[shared])
    (row,) = view.edit_rows
    assert row.proposers == ["alice", "zoe"]      # kept sorted for the sort key
    assert _rows(view) == [("alice", 9, 1)]


def test_proposers_are_alphabetical_regardless_of_submission_order():
    shared = _reid(9, 1)
    view = _view_for(zoe=[shared], bob=[shared], alice=[shared])
    assert view.edit_rows[0].proposers == ["alice", "bob", "zoe"]


def test_display_order_does_not_change_the_apply_order():
    # The real hazard the display sort creates: change_clusterID edits CHAIN.
    # "fold 36 into 24, then all of that into 1" must stay in that sequence —
    # applying 24→1 first leaves a cluster 24 behind. apply_recommendation
    # walks rec.edits strictly in order, so the apply order has to remain
    # submission order no matter how the table is sorted.
    # (Observed in production: mll on 2200+420u proposes 51→37 AND 37→51.)
    chain = [_reid(36, 24), _reid(24, 1)]
    view = _view_for(zoe=chain)

    # display: target 1 before target 24, i.e. the REVERSE of the chain
    assert _rows(view) == [("zoe", 24, 1), ("zoe", 36, 24)]
    # apply: submission order, chain intact
    by_key = {r.key: r for r in view.edit_rows}
    assert [(by_key[k].edit["from_id"], by_key[k].edit["to_id"])
            for k in view.edit_apply_order] == [(36, 24), (24, 1)]
    assert view.store_payload()["edit_order"] == view.edit_apply_order


def test_composed_rec_follows_the_apply_order_not_the_table():
    chain = [_reid(36, 24), _reid(24, 1)]
    view = _view_for(zoe=chain)
    rec = compose_aggregated(
        "src", "admin",
        robustness_finals={}, robustness_reasons={},
        accepted_edit_keys=[r.key for r in view.edit_rows],
        edit_reasons={}, store_payload=view.store_payload(),
    )
    assert [(e.from_id, e.to_id) for e in rec.edits] == [(36, 24), (24, 1)]


def _chain_df():
    """Three clusters on DISJOINT epochs, so merging them all into 1 is clean
    (overlapping epochs would trip the 999 park rule and obscure the point)."""
    spans = {1: (2000.0, 2004.0), 24: (2005.0, 2009.0), 36: (2010.0, 2014.0)}
    rows = [dict(clusterID=cid, epoch=lo + i, robust=True, use_in_fit=True)
            for cid, (lo, hi) in spans.items() for i in range(5)]
    return pd.DataFrame(rows)


def test_chained_reid_applies_to_one_cluster():
    # End-to-end proof of why the apply order matters. Both edits accepted:
    # in submission order the chain collapses 36 and 24 into 1...
    df = _chain_df()
    view = build_aggregation_view(
        "src",
        [Recommendation(source="src", model="current", reviewer="zoe",
                        edits=[_reid(36, 24), _reid(24, 1)])],
        df)
    rec = compose_aggregated(
        "src", "admin", robustness_finals={}, robustness_reasons={},
        accepted_edit_keys=[r.key for r in view.edit_rows],
        edit_reasons={}, store_payload=view.store_payload())
    assert sorted(apply_recommendation(df, rec).clusterID.unique()) == [1]


def test_the_reversed_chain_really_does_produce_a_different_model():
    # ...and in the table's (target-ascending) order it does NOT: 24 goes to 1
    # first, then 36 lands on the now-empty 24 and stays there. This is the
    # whole reason display order and apply order are kept separate.
    df = _chain_df()
    reversed_rec = Recommendation(
        source="src", model="current", reviewer="admin",
        edits=[_reid(24, 1), _reid(36, 24)])
    assert sorted(apply_recommendation(df, reversed_rec).clusterID.unique()) \
        == [1, 24]


def test_the_ledger_narrates_edits_in_apply_order():
    # The entry records what the run DID, so a chain has to read in the order
    # it executed — not in the table's reviewer/target sort, which for this
    # chain is exactly reversed.
    view = _view_for(zoe=[_reid(36, 24), _reid(24, 1)])
    keys = [r.key for r in view.edit_rows]

    entry = stage3_ledger_entry(
        view, finals={}, rob_reasons={}, accepted_keys=keys, edit_reasons={},
        applied_by="admin", date="2026-11-29", backup_ref="backups/backup_007")

    body = entry.split("Cross-ID / use-in-fit", 1)[1]
    assert body.index("Re-ID 36 → 24") < body.index("Re-ID 24 → 1")
    # ...while the table still reads target-ascending
    assert [r.description for r in view.edit_rows] == [
        "Re-ID 24 → 1 (all epochs)", "Re-ID 36 → 24 (all epochs)"]


def test_the_ledger_lists_rejected_edits_too():
    # Not-accepted rows are in no apply sequence; they must still appear.
    view = _view_for(zoe=[_reid(36, 24), _reid(24, 1)])
    entry = stage3_ledger_entry(
        view, finals={}, rob_reasons={}, accepted_keys=[], edit_reasons={},
        applied_by="admin", date="2026-11-29", backup_ref="none")
    assert entry.count("✗ not applied") == 2


def test_apply_order_rows_survive_a_hand_built_view():
    # edit_apply_order defaults to empty (dataclass default), e.g. a view
    # assembled in a test or an older pickle — fall back to the row order
    # rather than dropping every edit from the ledger.
    view = _view_for(zoe=[_reid(36, 24), _reid(24, 1)])
    bare = AggregationView(
        source=view.source, submissions=view.submissions,
        reviewers=view.reviewers, robustness_rows=[],
        edit_rows=view.edit_rows, comments=[])
    assert bare.edit_rows_in_apply_order() == view.edit_rows
    assert bare.store_payload()["edit_order"] == [r.key for r in view.edit_rows]
