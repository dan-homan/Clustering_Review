"""A source closed to a reviewer must not offer "Visualize recommendations".

The only thing left to visualize on such a source is the reviewer's own
`current/` draft: unfinishable (the panel is locked), unsubmittable
(`_do_submit` refuses) and, on screen, indistinguishable from the live model.
So the checkbox is disabled and forced off, AND `_resolve_df_for_plot` refuses
to apply the draft — the UI state is cosmetic, the server guard is the contract
(same split as the feature-ID lock). `--admin` is never locked.

Reviewer decision 2026-12-08.
"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from mojave_review.app import create_app
from mojave_review.recommendations.schema import Recommendation, ClusterFeedback
from mojave_review.recommendations.store import reviewer_slug, save_recommendation

REVIEWER = "Test Reviewer"
#: Status line → the phase it parses to. `open` is the only editable one.
CASES = {
    "final": "Stage 3 done · applied 2026-12-01",
    "open": "Stage 2 done",
    "stage2": "Stage 1 done",
}


def _write_model(csv_path):
    rows = []
    for i in range(6):
        for cid in (0, 1):
            rows.append(dict(
                source=csv_path.name.split(".")[0], band="u",
                ep_name=f"{2000 + i}_01_01", epoch=2000.0 + i,
                clusterID=cid, origID=cid,
                avg_x=1.0 * cid + 0.1 * i, avg_y=0.5 * cid,
                core_x=0.0, core_y=0.0,
                fwhm_maj=0.5, fwhm_min=0.4, iflux=1.0, pflux=0.1, evpa=10.0,
                robust=True, use_in_fit=True, select=False,
                bmaj=1.0, bmin=0.8, bpa=0.0, inoise=1e-4, pnoise=1e-4,
            ))
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(csv_path, index=False)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    """One project, one source per phase, each with the SAME pending draft:
    cluster 1 voted non-robust. Visualizing it turns cluster 1 slategray, so
    the rendered colour is a direct read-out of whether the draft was applied.
    """
    root = tmp_path_factory.mktemp("vislock")
    results, recs, notes = root / "Results", root / "recommendations", root / "notes"
    notes.mkdir()
    folders = {}
    for phase, status in CASES.items():
        src = f"000{len(folders)}-066u"
        folder = results / f"{src}_1994.00-2026.00"
        _write_model(folder / f"{src}.1994.00-2026.00.merged_win_results.csv")
        (notes / f"{src}.md").write_text(f"# {src}\n\nStatus: {status}\n")
        # The draft on disk, as `_load_for_source` would find it. The
        # figure tests drive the same opinion through the live store (see
        # `_base`), which is the path a loaded draft actually takes.
        save_recommendation(recs, Recommendation(
            source=src, model="current", reviewer=REVIEWER,
            cluster_feedback={"1": ClusterFeedback(recommended_robust=False)},
        ))
        assert (recs / src / "current" / f"{reviewer_slug(REVIEWER)}.json").is_file()
        folders[phase] = str(folder.resolve())

    def build(admin: bool):
        app = create_app(results_dir=results, recommendations_dir=recs,
                         cache_dir=root / "cache", reviewer=REVIEWER,
                         admin=admin)
        return app, app.server.test_client()

    return build, folders


def _post(app, http, output_key, values, changed="model-picker.value"):
    map_key, spec = next((k, cb) for k, cb in app.callback_map.items()
                         if output_key in k)
    inputs = []
    for i in spec["inputs"]:
        assert i["id"] in values, f"need a value for {i['id']}.{i['property']}"
        inputs.append({"id": i["id"], "property": i["property"],
                       "value": values[i["id"]]})
    out = spec["output"]
    out = out if isinstance(out, (list, tuple)) else [out]
    outputs = [{"id": o.component_id, "property": o.component_property}
               for o in out]
    r = http.post("/_dash-update-component", json={
        "output": map_key,
        "outputs": outputs if len(outputs) > 1 else outputs[0],
        "inputs": inputs, "changedPropIds": [changed],
    })
    assert r.status_code == 200, r.data[:400]
    return r.get_json()["response"]


def _base(folder, **over):
    v = {
        "source-picker": folder, "model-picker": "current",
        "view-picker": "Position", "right-pane-mode": "Position",
        "epoch-slider": 0, "vector-scale": 1.0, "selection-store": None,
        # Forced ON in every call: the point is that a locked source must
        # ignore it, not that the client politely sends the right thing.
        "visualize-checkbox": ["yes"],
        # `_resolve_df_for_plot` composes the pending rec from the panel's
        # LIVE state, so this store is how a loaded draft actually reaches a
        # figure: `_load_for_source` fills it from `current/<slug>.json` and
        # the panel lock doesn't stop it. Row shape per
        # `recommendations_callbacks.build_rec_from_ui_state`: an opinion is
        # recorded only where the pick differs from `current_robust`.
        "cluster-feedback-table": [
            {"clusterID": 1, "current_robust": "Robust",
             "recommended_robust": "Non-robust", "comment": ""},
        ],
        "edits-store": None,
        "no-changes-checkbox": [], "hide-non-robust-checkbox": [],
        "only-3sigma-checkbox": [], "use-fits-checkbox": [],
        "stack-image-checkbox": [], "astrometry-checkbox": [],
        "numbering-checkbox": ["cluster"], "reload-counter": 0,
        "agg-preview-rec": None, "summary-reset-counter": 0,
        "overlay-reset-counter": 0,
    }
    v.update(over)
    return v


def _draft_is_visible(app, http, folder):
    """True when the summary shows cluster 1 as non-robust, i.e. the pending
    recommendation reached the figure. Cluster 1 is `robust=True` in the CSV,
    so slategray can only come from the applied rec."""
    fig = _post(app, http, "summary-graph.figure", _base(folder))["summary-graph"]["figure"]
    # Non-robust clusters are drawn slategray (plots/summary._cluster_style).
    return any("slategray" in json.dumps(tr.get("marker", {}))
               for tr in fig["data"])


# --------------------------------------------------------------------------
# The checkbox
# --------------------------------------------------------------------------

@pytest.mark.parametrize("phase", sorted(CASES))
def test_the_checkbox_is_disabled_and_off_exactly_when_locked(env, phase):
    build, folders = env
    app, http = build(admin=False)
    body = _post(app, http, "visualize-checkbox.options",
                 {"model-picker": "current", "source-picker": folders[phase]},
                 changed="source-picker.value")
    opts = body["visualize-checkbox"]["options"]
    locked = phase != "open"
    assert opts[0]["disabled"] is locked, (phase, opts)
    if locked:
        # Forced off, and it says why rather than greying out in silence.
        assert body["visualize-checkbox"]["value"] == []
        assert "closed" in opts[0]["label"]
    else:
        assert "closed" not in opts[0]["label"]


def test_admin_keeps_the_checkbox_on_a_finalized_source(env):
    build, folders = env
    app, http = build(admin=True)
    body = _post(app, http, "visualize-checkbox.options",
                 {"model-picker": "current", "source-picker": folders["final"]},
                 changed="source-picker.value")
    assert body["visualize-checkbox"]["options"][0]["disabled"] is False


# --------------------------------------------------------------------------
# The server guard — what actually matters
# --------------------------------------------------------------------------

@pytest.mark.parametrize("phase", sorted(CASES))
def test_a_forced_visualize_cannot_apply_a_draft_on_a_locked_source(env, phase):
    """`visualize-checkbox` is sent as ["yes"] regardless, exactly as a stale
    client would. The draft must reach the figure only where editing is open."""
    build, folders = env
    app, http = build(admin=False)
    assert _draft_is_visible(app, http, folders[phase]) is (phase == "open"), phase


def test_the_same_draft_is_visible_to_an_admin(env):
    """Proves the guard is the lock and not a broken draft: the identical file
    on the identical source renders when the viewer isn't locked."""
    build, folders = env
    app, http = build(admin=True)
    assert _draft_is_visible(app, http, folders["final"])
