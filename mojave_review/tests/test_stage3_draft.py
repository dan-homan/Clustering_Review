"""Stage-3 aggregation drafts: the admin's in-progress decisions must survive a
model switch, a source switch and a restart, and must be cleared when the round
is concluded."""

from __future__ import annotations

import json

import pandas as pd

from mojave_review.recommendations.aggregate import build_aggregation_view
from mojave_review.recommendations.schema import (
    ClusterFeedback, Edit, Recommendation,
)
from mojave_review.recommendations.stage3_draft import (
    Stage3Draft, delete_drafts, draft_path, load_draft, save_draft,
)
from mojave_review.ui.aggregation import build_aggregation_children


SOURCE = "0925+504u"
ADMIN = "Dan Homan"


def _current_df():
    rows = []
    for cid, robust in [(0, True), (1, True), (2, False), (3, True)]:
        for ep in (2000.0, 2001.0, 2002.0, 2003.0, 2004.0):
            rows.append(dict(clusterID=cid, epoch=ep, robust=robust,
                             use_in_fit=True))
    return pd.DataFrame(rows)


def _recs():
    merge = Edit(op="change_clusterID", scope="all_epochs", from_id=3, to_id=1)
    return [
        Recommendation(
            source=SOURCE, model="current", reviewer="mll",
            cluster_feedback={"1": ClusterFeedback(recommended_robust=False)},
            edits=[merge],
        ),
        Recommendation(
            source=SOURCE, model="current", reviewer="vmakeev",
            cluster_feedback={"2": ClusterFeedback(recommended_robust=True)},
            edits=[],
        ),
    ]


def _view():
    return build_aggregation_view(SOURCE, _recs(), _current_df())


# ---------------------------------------------------------------------------
# store round-trip
# ---------------------------------------------------------------------------

def test_round_trip(tmp_path):
    d = Stage3Draft(
        source=SOURCE, admin=ADMIN,
        robustness_finals={"1": "robust"},
        robustness_reasons={"1": "slow but real"},
        accepted_edit_keys=["k1"],
        edit_reasons={"k1": "agreed"},
        note_text="hand-trimmed prose",
    )
    p = save_draft(tmp_path, d)
    assert p == draft_path(tmp_path, SOURCE, ADMIN)
    assert p.is_file()

    back = load_draft(tmp_path, SOURCE, ADMIN)
    assert back.robustness_finals == {"1": "robust"}
    assert back.robustness_reasons == {"1": "slow but real"}
    assert back.accepted_edit_keys == ["k1"]
    assert back.edit_reasons == {"k1": "agreed"}
    assert back.note_text == "hand-trimmed prose"


def test_empty_draft_is_not_written(tmp_path):
    # A panel at its defaults records nothing; "" is the dropdown's
    # no-decision value and must not count as content.
    d = Stage3Draft(source=SOURCE, admin=ADMIN,
                    robustness_finals={"1": ""}, robustness_reasons={"1": "  "})
    assert d.is_empty()
    assert save_draft(tmp_path, d) is None
    assert not draft_path(tmp_path, SOURCE, ADMIN).is_file()


def test_clearing_a_draft_removes_the_file(tmp_path):
    save_draft(tmp_path, Stage3Draft(source=SOURCE, admin=ADMIN,
                                     accepted_edit_keys=["k1"]))
    assert draft_path(tmp_path, SOURCE, ADMIN).is_file()
    save_draft(tmp_path, Stage3Draft(source=SOURCE, admin=ADMIN))
    assert not draft_path(tmp_path, SOURCE, ADMIN).is_file()


def test_corrupt_draft_reads_as_empty(tmp_path):
    p = draft_path(tmp_path, SOURCE, ADMIN)
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    assert load_draft(tmp_path, SOURCE, ADMIN).is_empty()


def test_drafts_are_per_admin(tmp_path):
    save_draft(tmp_path, Stage3Draft(source=SOURCE, admin="Dan Homan",
                                     accepted_edit_keys=["k1"]))
    save_draft(tmp_path, Stage3Draft(source=SOURCE, admin="Other Admin",
                                     accepted_edit_keys=["k2"]))
    assert load_draft(tmp_path, SOURCE, "Dan Homan").accepted_edit_keys == ["k1"]
    assert load_draft(tmp_path, SOURCE, "Other Admin").accepted_edit_keys == ["k2"]


def test_delete_drafts_clears_every_admin_but_not_the_staged_rec(tmp_path):
    save_draft(tmp_path, Stage3Draft(source=SOURCE, admin="Dan Homan",
                                     accepted_edit_keys=["k1"]))
    save_draft(tmp_path, Stage3Draft(source=SOURCE, admin="Other Admin",
                                     accepted_edit_keys=["k2"]))
    staged = tmp_path / SOURCE / "stage3" / "aggregated.json"
    staged.write_text("{}")

    removed = delete_drafts(tmp_path, SOURCE)

    assert len(removed) == 2
    assert load_draft(tmp_path, SOURCE, "Dan Homan").is_empty()
    assert load_draft(tmp_path, SOURCE, "Other Admin").is_empty()
    assert staged.is_file(), "the staged aggregated rec is not a draft"


def test_delete_drafts_on_a_source_with_none(tmp_path):
    assert delete_drafts(tmp_path, SOURCE) == []


# ---------------------------------------------------------------------------
# the panel renders the draft back
# ---------------------------------------------------------------------------

def _inputs_by_type(children):
    """Walk the rendered component tree, collecting every pattern-matched
    decision input keyed by (type, cid-or-key)."""
    out = {}

    def walk(node):
        cid = getattr(node, "id", None)
        if isinstance(cid, dict) and "type" in cid:
            out[(cid["type"], cid.get("cid", cid.get("key")))] = node
        kids = getattr(node, "children", None)
        if isinstance(kids, (list, tuple)):
            for k in kids:
                walk(k)
        elif kids is not None:
            walk(kids)

    for c in children:
        walk(c)
    return out


def test_panel_defaults_without_a_draft():
    view = _view()
    found = _inputs_by_type(build_aggregation_children(view))
    # cluster 1: current robust + one non-robust vote = tie -> current (robust)
    assert found[("agg-rob-final", 1)].value == "robust"
    assert found[("agg-rob-reason", 1)].value == ""
    key = view.edit_rows[0].key
    assert found[("agg-edit-accept", key)].value == []
    assert found[("agg-edit-reason", key)].value == ""


def test_panel_restores_a_draft():
    view = _view()
    key = view.edit_rows[0].key
    draft = Stage3Draft(
        source=SOURCE, admin=ADMIN,
        robustness_finals={"1": "non-robust"},
        robustness_reasons={"1": "two epochs only"},
        accepted_edit_keys=[key],
        edit_reasons={key: "same feature"},
    )
    found = _inputs_by_type(build_aggregation_children(view, draft))

    assert found[("agg-rob-final", 1)].value == "non-robust"
    assert found[("agg-rob-reason", 1)].value == "two epochs only"
    assert found[("agg-edit-accept", key)].value == ["y"]
    assert found[("agg-edit-reason", key)].value == "same feature"


def test_draft_can_restore_an_explicit_no_decision():
    # "—" is a real choice the admin can make over the computed default; it has
    # to come back as "—", not be re-defaulted.
    view = _view()
    draft = Stage3Draft(source=SOURCE, admin=ADMIN,
                        robustness_finals={"1": ""}, accepted_edit_keys=["x"])
    found = _inputs_by_type(build_aggregation_children(view, draft))
    assert found[("agg-rob-final", 1)].value == ""


def test_stale_draft_keys_are_ignored():
    # A vote withdrawn / an edit re-keyed between sessions must not break the
    # render; the rows that still exist keep their picks.
    view = _view()
    draft = Stage3Draft(source=SOURCE, admin=ADMIN,
                        robustness_finals={"1": "non-robust", "99": "robust"},
                        accepted_edit_keys=["gone"],
                        edit_reasons={"gone": "stale"})
    found = _inputs_by_type(build_aggregation_children(view, draft))
    assert ("agg-rob-final", 99) not in found
    assert found[("agg-rob-final", 1)].value == "non-robust"
    key = view.edit_rows[0].key
    assert found[("agg-edit-accept", key)].value == []


# ---------------------------------------------------------------------------
# the autosave's "only non-default picks" contract
# ---------------------------------------------------------------------------

def test_store_payload_publishes_the_robustness_defaults():
    view = _view()
    payload = view.store_payload()
    assert payload["rob_defaults"] == {
        str(r.cid): ("robust" if r.default_final else "non-robust")
        for r in view.robustness_rows
    }
    # ...and the defaults match what the panel actually renders, which is what
    # lets the autosave store only the picks that differ.
    found = _inputs_by_type(build_aggregation_children(view))
    for cid_str, want in payload["rob_defaults"].items():
        assert found[("agg-rob-final", int(cid_str))].value == want
