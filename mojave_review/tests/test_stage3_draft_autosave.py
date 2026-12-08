"""The admin aggregation panel's autosave callbacks, exercised through the
registered callback graph.

Covers the two things unit tests on the store can't: that both callbacks
register without breaking the admin callback graph (a duplicated output missing
`allow_duplicate=True` registers fine server-side but kills the whole client
graph — see the gotcha in CLAUDE.md), and that the decision autosave records
only the picks that DIFFER from the panel's computed defaults.
"""

from __future__ import annotations

import dash
import pytest

from mojave_review.recommendations.stage3_draft import draft_path, load_draft
from mojave_review.ui import callbacks as cb


ADMIN = "Dan Homan"
SOURCE = "0925+504u"
_OUT = {"id": "agg-draft-status", "property": "children"}


@pytest.fixture
def app_and_recs(tmp_path):
    (tmp_path / "Results").mkdir()
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    cb.register_callbacks(
        app,
        results_dir=tmp_path / "Results",
        recommendations_dir=tmp_path / "recommendations",
        cache_dir=tmp_path / "cache",
        reviewer=ADMIN,
        admin=True,
    )
    return app, tmp_path / "recommendations"


def _decision_cb(app):
    return app.callback_map["agg-draft-status.children"]["callback"]


def _store(**rob_defaults):
    return {"source": SOURCE, "edits": {"k1": {}}, "edit_order": ["k1"],
            "rob_defaults": dict(rob_defaults)}


#: A source folder whose name parses back to SOURCE, and a model with no
#: featureID column — so the feature-ID lock is inactive and the autosave runs.
FOLDER = f"/data/Results/{SOURCE}_1994.00-2026.00"


def _call(fn, *, finals, accepts, reasons, edit_reasons, store,
          numbering=("cluster",)):
    """Invoke the decision autosave with one row per robustness final and a
    single edit row keyed 'k1'."""
    cids = sorted(store["rob_defaults"], key=int)
    return fn(
        [finals[c] for c in cids],                                  # final values
        accepts,                                                    # accept values
        [1] * len(cids), [0],                                       # n_blur inputs
        [{"type": "agg-rob-final", "cid": int(c)} for c in cids],
        [reasons.get(c, "") for c in cids],
        [{"type": "agg-rob-reason", "cid": int(c)} for c in cids],
        [{"type": "agg-edit-accept", "key": "k1"}],
        [edit_reasons.get("k1", "")],
        [{"type": "agg-edit-reason", "key": "k1"}],
        store,
        list(numbering), FOLDER, "current",
        outputs_list=_OUT,
    )


def test_only_non_default_picks_are_stored(app_and_recs):
    app, recs = app_and_recs
    store = _store(**{"1": "robust", "2": "non-robust"})
    _call(_decision_cb(app),
          finals={"1": "non-robust", "2": "non-robust"},
          accepts=[["y"]],
          reasons={"1": "too few epochs"},
          edit_reasons={},
          store=store)

    d = load_draft(recs, SOURCE, ADMIN)
    # cluster 2 was left at its computed default -> not recorded
    assert d.robustness_finals == {"1": "non-robust"}
    assert d.robustness_reasons == {"1": "too few epochs"}
    assert d.accepted_edit_keys == ["k1"]
    assert d.source == SOURCE and d.admin == ADMIN


def test_an_untouched_panel_leaves_no_draft_file(app_and_recs):
    # Merely opening a source must not litter recommendations/ with drafts.
    app, recs = app_and_recs
    store = _store(**{"1": "robust", "2": "non-robust"})
    _call(_decision_cb(app),
          finals={"1": "robust", "2": "non-robust"},
          accepts=[[]], reasons={}, edit_reasons={}, store=store)
    assert not draft_path(recs, SOURCE, ADMIN).exists()


def test_reverting_every_pick_clears_the_draft(app_and_recs):
    app, recs = app_and_recs
    fn = _decision_cb(app)
    store = _store(**{"1": "robust"})
    _call(fn, finals={"1": "non-robust"}, accepts=[["y"]],
          reasons={}, edit_reasons={}, store=store)
    assert draft_path(recs, SOURCE, ADMIN).is_file()

    _call(fn, finals={"1": "robust"}, accepts=[[]],
          reasons={}, edit_reasons={}, store=store)
    assert not draft_path(recs, SOURCE, ADMIN).exists()


def test_no_source_in_the_view_store_writes_nothing(app_and_recs):
    # agg-view-store is None before a source is picked; the autosave must not
    # invent a draft (and must not raise).
    app, recs = app_and_recs
    out = _decision_cb(app)(
        [], [], [], [], [], [], [], [], [], [], None,
        ["cluster"], FOLDER, "current", outputs_list=_OUT,
    )
    # an empty response body == every output no_update
    assert out == '{"multi":true,"response":{}}'
    assert not (recs / SOURCE).exists()


def test_the_note_box_autosaves_separately(app_and_recs):
    # Its own callback keyed on blur, so a panel rebuild (which re-fires the
    # decision autosave) can never carry the outgoing source's prose over.
    app, recs = app_and_recs
    note_cb = [v for k, v in app.callback_map.items()
               if k.startswith("agg-draft-status.children@")][0]["callback"]
    note_cb(1, "trimmed prose", FOLDER, outputs_list=_OUT)

    d = load_draft(recs, SOURCE, ADMIN)
    assert d.note_text == "trimmed prose"
    assert d.robustness_finals == {}


def test_note_and_decisions_do_not_clobber_each_other(app_and_recs):
    app, recs = app_and_recs
    note_cb = [v for k, v in app.callback_map.items()
               if k.startswith("agg-draft-status.children@")][0]["callback"]
    note_cb(1, "trimmed prose", FOLDER, outputs_list=_OUT)
    _call(_decision_cb(app), finals={"1": "non-robust"}, accepts=[[]],
          reasons={}, edit_reasons={}, store=_store(**{"1": "robust"}))

    d = load_draft(recs, SOURCE, ADMIN)
    assert d.note_text == "trimmed prose"
    assert d.robustness_finals == {"1": "non-robust"}


def _seed_cb(app):
    """The dated-note box's seeding callback."""
    return [v for k, v in app.callback_map.items()
            if k.startswith("stage3-note-input.value")][0]["callback"]


def _note_save_cb(app):
    """The note box's own blur autosave (the allow_duplicate twin)."""
    return [v for k, v in app.callback_map.items()
            if k.startswith("agg-draft-status.children@")][0]["callback"]


def _seed(app, folder, *, triggered):
    from dash._utils import AttributeDict
    return _seed_cb(app)(
        folder, 1, 0, 0,
        outputs_list={"id": "stage3-note-input", "property": "value"},
        callback_context=AttributeDict({
            "triggered_inputs": [{"prop_id": f"{triggered}"}],
            "updated_props": {},
        }),
    )


def test_reseeding_discards_the_drafted_prose(app_and_recs):
    # "↻ Reseed from submissions" replaces the box programmatically, which
    # fires no blur — without clearing the draft the next visit would restore
    # the very text the admin just discarded.
    app, recs = app_and_recs
    folder = FOLDER
    _note_save_cb(app)(1, "trimmed prose", folder, outputs_list=_OUT)
    assert load_draft(recs, SOURCE, ADMIN).note_text == "trimmed prose"

    _seed(app, folder, triggered="reseed-stage3-note-btn.n_clicks")

    assert load_draft(recs, SOURCE, ADMIN).note_text == ""


def test_the_drafted_prose_survives_a_plain_source_visit(app_and_recs):
    app, recs = app_and_recs
    folder = FOLDER
    _note_save_cb(app)(1, "trimmed prose", folder, outputs_list=_OUT)

    out = _seed(app, folder, triggered="source-picker.value")

    assert "trimmed prose" in out
    assert load_draft(recs, SOURCE, ADMIN).note_text == "trimmed prose"
