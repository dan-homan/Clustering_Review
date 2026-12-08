"""featureID is a DISPLAY relabel of clusterID, and feature-ID mode is
read-only.

Two independent contracts:

* the labelling itself — present/absent column, the 1:1 map, and what happens
  to a cluster that holds two features after a visualized merge;
* the lock — while feature numbers are on screen, nothing that writes a
  clusterID-keyed decision may run.
"""

from __future__ import annotations

import pandas as pd
import pytest

from mojave_review.data.feature_ids import (
    CLUSTER_LABELS, ClusterLabels, cluster_labels_for, feature_ids_default_on,
    feature_label_map, has_feature_ids,
)
from mojave_review.plots.summary import build_summary_figure
from mojave_review.ui.numbering import (
    CLUSTER_MODE, feature_ids_active, wants_cluster_ids,
)


def _df(with_feature_ids: bool = True, n_epochs: int = 6):
    """Core + three clusters, relabelled the way the pipeline does it: robust
    features get low numbers, the non-robust one goes to the 200 block."""
    fid = {0: 0, 1: 1, 2: 4, 13: 200, -1: -1}
    rows = []
    for i in range(n_epochs):
        for cid, robust in [(-1, False), (0, True), (1, True), (2, True),
                            (13, False)]:
            r = dict(
                source="0003-066u", band="u", ep_name=f"{2000 + i}_01_01",
                epoch=2000.0 + i, clusterID=cid, origID=cid,
                avg_x=0.4 * cid, avg_y=0.2 * cid, core_x=0.0, core_y=0.0,
                fwhm_maj=0.5, fwhm_min=0.4, iflux=1.0, pflux=0.1, evpa=10.0,
                robust=robust, use_in_fit=True, select=False,
                bmaj=1.0, bmin=0.8, bpa=0.0, inoise=1e-4, pnoise=1e-4,
            )
            if with_feature_ids:
                r["featureID"] = fid[cid]
            rows.append(r)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# the labelling
# ---------------------------------------------------------------------------

def test_presence_detection():
    assert has_feature_ids(_df(True))
    assert not has_feature_ids(_df(False))
    assert not has_feature_ids(None)


def test_an_all_nan_column_does_not_count():
    df = _df(True)
    df["featureID"] = pd.NA
    assert not has_feature_ids(df)


def test_label_map_is_the_pipeline_relabel():
    assert feature_label_map(_df(True)) == {
        -1: "-1", 0: "0", 1: "1", 2: "4", 13: "200"}


def test_a_cluster_holding_two_features_names_both():
    # What a visualized merge produces: apply_recommendation rewrites
    # clusterID and leaves featureID alone, so cluster 1 ends up holding
    # features 1 and 4. Naming both is the honest answer (and explains why two
    # tracks became one); silently picking one would not be.
    df = _df(True)
    df.loc[df.clusterID == 2, "clusterID"] = 1
    assert feature_label_map(df)[1] == "1+4"


def test_cluster_labels_for_falls_back_without_a_branch():
    assert cluster_labels_for(_df(True), False) is CLUSTER_LABELS
    assert cluster_labels_for(_df(False), True) is CLUSTER_LABELS
    assert cluster_labels_for(None, True) is CLUSTER_LABELS
    labels = cluster_labels_for(_df(True), True)
    assert labels.is_feature and labels.noun == "feature"


def test_an_unmapped_cluster_falls_back_to_its_clusterid():
    # A re-ID to a brand-new number has no feature identity; printing the
    # clusterID beats printing nothing.
    labels = cluster_labels_for(_df(True), True)
    assert labels.text(77) == "77"


def test_default_numbering_is_feature_ids_only_once_final():
    assert feature_ids_default_on("final")
    for phase in ("stage1", "stage2", "open"):
        assert not feature_ids_default_on(phase), phase


def test_badge_suffix_states_the_mode_once():
    assert cluster_labels_for(_df(True), True).badge_suffix() == "feature IDs"
    assert CLUSTER_LABELS.badge_suffix() == ""


# ---------------------------------------------------------------------------
# the figures
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("view", ["Position", "Position Angle", "Flux",
                                  "Polarization", "Kinematics"])
def test_every_view_relabels_its_legend(view):
    df = _df(True)
    cluster = build_summary_figure(df, view=view)
    feature = build_summary_figure(df, view=view,
                                   labels=cluster_labels_for(df, True))

    def legend(fig):
        return {t.name for t in fig.data if t.name and t.name != "core"}

    assert legend(cluster), f"{view} drew no legend entries"
    # cluster 2 -> feature 4 is the discriminating relabel present in every view
    assert legend(cluster) != legend(feature), view
    assert legend(feature) <= {"-1", "0", "1", "4", "200"}, legend(feature)


def test_legend_title_follows_the_numbering():
    # A reader must never see "Feature 3" listed under a "Cluster" heading.
    df = _df(True)
    assert build_summary_figure(
        df, view="Position").layout.legend.title.text == "Cluster"
    assert build_summary_figure(
        df, view="Position",
        labels=cluster_labels_for(df, True)).layout.legend.title.text == "Feature"


def test_legend_title_matches_the_hover_noun():
    labels = cluster_labels_for(_df(True), True)
    assert labels.legend_title.lower() == labels.noun
    assert CLUSTER_LABELS.legend_title == "Cluster"


def test_hover_noun_changes_with_the_mode():
    df = _df(True)
    cluster = build_summary_figure(df, view="Position")
    feature = build_summary_figure(df, view="Position",
                                   labels=cluster_labels_for(df, True))
    assert any("cluster " in (t.hovertemplate or "") for t in cluster.data)
    assert any("feature " in (t.hovertemplate or "") for t in feature.data)


def test_styling_and_customdata_stay_on_the_clusterid():
    # The whole reason the relabel is display-only: clusterID carries reserved
    # values (0 core, -1 unassigned, 999 park, >=1000 synthetic) that the
    # relabel does not preserve. Colour, legend gating and the click key must
    # therefore be identical in both modes.
    df = _df(True)
    cluster = build_summary_figure(df, view="Position")
    feature = build_summary_figure(df, view="Position",
                                   labels=cluster_labels_for(df, True))
    assert len(cluster.data) == len(feature.data)
    for a, b in zip(cluster.data, feature.data):
        assert a.marker.color == b.marker.color
        assert a.marker.symbol == b.marker.symbol
        assert a.legendgroup == b.legendgroup       # keyed cid_<clusterID>
        assert a.customdata == b.customdata         # cd[0] is the clusterID


def test_synthetic_clusters_stay_out_of_the_legend_in_feature_mode():
    # A synthetic 1000 relabels to an ordinary-looking number, so only the
    # clusterID-based gate can keep it out of the legend.
    df = _df(True)
    extra = df[df.clusterID == 1].copy()
    extra["clusterID"] = 1000
    extra["featureID"] = 203
    df = pd.concat([df, extra], ignore_index=True)
    fig = build_summary_figure(df, view="Position",
                               labels=cluster_labels_for(df, True))
    assert "203" not in {t.name for t in fig.data if t.name}


# ---------------------------------------------------------------------------
# the lock predicate
# ---------------------------------------------------------------------------

def test_wants_cluster_ids():
    assert wants_cluster_ids([CLUSTER_MODE])
    assert not wants_cluster_ids([])
    assert not wants_cluster_ids(None)


def test_lock_is_off_when_the_model_has_no_feature_ids(monkeypatch):
    # The checkbox alone is not the answer: on a backup the plots render
    # cluster numbers whatever the box says, and locking the panel then would
    # be inexplicable.
    import mojave_review.ui.numbering as nb

    class _B:
        cluster_df = _df(False)

    monkeypatch.setattr(nb, "load_bundle", lambda *a, **k: _B())
    assert not feature_ids_active([], "/x/Results/s_1994.00-2026.00", "backup_001")


def test_lock_is_on_only_when_feature_ids_are_really_showing(monkeypatch):
    import mojave_review.ui.numbering as nb

    class _B:
        cluster_df = _df(True)

    monkeypatch.setattr(nb, "load_bundle", lambda *a, **k: _B())
    folder = "/x/Results/s_1994.00-2026.00"
    assert feature_ids_active([], folder, "current")
    assert not feature_ids_active([CLUSTER_MODE], folder, "current")


def test_a_load_failure_reads_as_editable(monkeypatch):
    # Failing closed would lock the panel on an unrelated error.
    import mojave_review.ui.numbering as nb

    def _boom(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(nb, "load_bundle", _boom)
    assert not feature_ids_active([], "/x/Results/s_1994.00-2026.00", "current")


def test_rec_model_inspects_the_current_table():
    from mojave_review.ui.numbering import effective_model
    assert effective_model("rec:mll") == "current"
    assert effective_model("backup_001") == "backup_001"
    assert effective_model("current") == "current"


# ---------------------------------------------------------------------------
# the lock is wired into every write path, not just the styling
# ---------------------------------------------------------------------------

def _app(tmp_path, source="0003-066u", phase_final=True):
    """A one-source app whose current model carries feature IDs."""
    from mojave_review.app import create_app
    results = tmp_path / "Results"
    folder = results / f"{source}_1994.00-2026.00"
    folder.mkdir(parents=True)
    _df(True).to_csv(
        folder / f"{source}.1994.00-2026.00.merged_win_results.csv", index=False)
    recs = tmp_path / "recommendations"
    if phase_final:
        notes = tmp_path / "notes"
        notes.mkdir()
        (notes / f"{source}.md").write_text(
            "Status: Stage 3 done · applied 2026-12-01\n")
    app = create_app(results_dir=results, recommendations_dir=recs,
                     cache_dir=tmp_path / "cache", reviewer="Dan Homan",
                     admin=True)
    return app, recs, str(folder.resolve())


def _cb(app, prefix):
    return _spec(app, prefix)["callback"]


def _spec(app, prefix, n_outputs=None):
    """The registered callback whose key starts with ``prefix``.

    ``n_outputs`` disambiguates a property that several callbacks write: the
    autosave's single ``save-indicator.children`` vs the source-load
    callback's many outputs, which share the prefix.
    """
    # A multi-output callback is keyed "..a.prop...b.prop..", so a plain
    # startswith only finds the single-output ones.
    hits = [v for k, v in app.callback_map.items() if k.startswith(prefix)]
    if not hits:
        hits = [v for k, v in app.callback_map.items() if prefix in k]
    assert hits, f"no callback keyed {prefix!r}"
    if n_outputs is not None:
        hits = [v for v in hits
                if len(v["output"] if isinstance(v["output"], (list, tuple))
                       else [v["output"]]) == n_outputs]
        assert hits, f"no {n_outputs}-output callback keyed {prefix!r}"
    return hits[0]


def test_a_final_source_opens_in_feature_id_mode(tmp_path):
    app, _recs, folder = _app(tmp_path, phase_final=True)
    import json
    out = [{"id": "numbering-checkbox", "property": "value"},
           {"id": "numbering-checkbox", "property": "options"}]
    r = json.loads(_cb(app, "numbering-checkbox.value")(
        folder, "current", 0, [CLUSTER_MODE], outputs_list=out))["response"]
    assert r["numbering-checkbox"]["value"] == []


def test_a_live_source_opens_in_cluster_id_mode(tmp_path):
    app, _recs, folder = _app(tmp_path, phase_final=False)
    import json
    out = [{"id": "numbering-checkbox", "property": "value"},
           {"id": "numbering-checkbox", "property": "options"}]
    r = json.loads(_cb(app, "numbering-checkbox.value")(
        folder, "current", 0, [CLUSTER_MODE], outputs_list=out))["response"]
    assert r["numbering-checkbox"]["value"] == [CLUSTER_MODE]
    # ...and the option is offered, not disabled
    assert r["numbering-checkbox"]["options"][0]["disabled"] is False


def test_the_reviewer_panel_locks_with_a_stated_reason(tmp_path):
    import json
    app, _recs, folder = _app(tmp_path)
    out = [{"id": "recommendations-panel", "property": "style"},
           {"id": "numbering-lock-note", "property": "children"}]
    fn = _cb(app, "..recommendations-panel.style")

    live = json.loads(fn("current", folder, [CLUSTER_MODE],
                         outputs_list=out))["response"]
    assert "pointerEvents" not in live["recommendations-panel"]["style"]
    assert live["numbering-lock-note"]["children"] == ""

    locked = json.loads(fn("current", folder, [], outputs_list=out))["response"]
    assert locked["recommendations-panel"]["style"]["pointerEvents"] == "none"
    assert "feature IDs" in locked["numbering-lock-note"]["children"]


def test_the_stage3_panel_locks_too(tmp_path):
    import json
    app, _recs, folder = _app(tmp_path)
    out = [{"id": "agg-controls-row", "property": "style"},
           {"id": "agg-panel-body", "property": "style"},
           {"id": "agg-numbering-lock-note", "property": "children"}]
    fn = _cb(app, "agg-numbering-lock-note.children")

    live = json.loads(fn([CLUSTER_MODE], folder, "current",
                         outputs_list=out))["response"]
    assert "pointerEvents" not in live["agg-panel-body"]["style"]

    locked = json.loads(fn([], folder, "current", outputs_list=out))["response"]
    assert locked["agg-panel-body"]["style"]["pointerEvents"] == "none"
    assert locked["agg-controls-row"]["style"]["pointerEvents"] == "none"
    assert "feature IDs" in locked["agg-numbering-lock-note"]["children"]


def test_autosave_refuses_to_write_in_feature_id_mode(tmp_path):
    # pointer-events:none only stops the mouse; the write must refuse too.
    import json
    from mojave_review.recommendations.store import rec_path
    app, recs, folder = _app(tmp_path)
    fn = _spec(app, "save-indicator.children@", n_outputs=1)["callback"]
    out = {"id": "save-indicator", "property": "children"}
    p = rec_path(recs, "0003-066u", "current", "Dan Homan")

    def save(numbering):
        return json.loads(fn("a comment", None, None, [], [],
                             [], [], [], [], [], [],
                             folder, "current", numbering,
                             outputs_list=out))["response"]

    assert save([]) == {}, "feature-ID mode must not save"
    assert not p.exists()

    assert "Saved" in save([CLUSTER_MODE])["save-indicator"]["children"]
    assert p.is_file()


def test_submit_refuses_in_feature_id_mode(tmp_path):
    import json
    from mojave_review.recommendations.store import submission_path
    app, recs, folder = _app(tmp_path)
    fn = _cb(app, "..submission-modal.style")
    spec = next(v for k, v in app.callback_map.items()
                if k.startswith("..submission-modal.style"))
    outs = [{"id": o.component_id, "property": o.component_property}
            for o in spec["output"]]
    args = [1, folder, "current", "a comment",
            [], [], [], [], [], [], [], []]
    path = submission_path(recs, "0003-066u", "Dan Homan")

    json.loads(spec["callback"](*args, [], outputs_list=outs))
    assert not path.exists(), "submitted while showing feature IDs"

    # The positive half, so this can't pass by submit being broken outright.
    json.loads(spec["callback"](*args, [CLUSTER_MODE], outputs_list=outs))
    assert path.is_file()


# ---------------------------------------------------------------------------
# legend ordering
# ---------------------------------------------------------------------------

def _legend_order(fig):
    """The order plotly.js will render, per its own comparator: legend GROUPS
    sort by the minimum legendrank in the group, then entries within a group by
    legendrank (ties keep trace order)."""
    group_min, names = {}, {}
    for i, t in enumerate(fig.data):
        grp = t.legendgroup or f"_solo{i}"
        rank = 1000 if t.legendrank is None else t.legendrank
        group_min[grp] = min(group_min.get(grp, rank), rank)
        if t.showlegend and t.name:
            names.setdefault(grp, (rank, i, t.name))
    return [names[g][2] for g in sorted(
        group_min, key=lambda g: (group_min[g], g)) if g in names]


@pytest.mark.parametrize("view", ["Position", "Flux", "Kinematics"])
def test_legend_is_sorted_by_the_displayed_number(view):
    # Traces are built in clusterID order, so features 4, 2, 3, 200 (clusters
    # 2, 3, 4, 13) would otherwise list in that scrambled order.
    df = _df(True)
    order = _legend_order(build_summary_figure(
        df, view=view, labels=cluster_labels_for(df, True)))
    assert order == sorted(order, key=float), order


@pytest.mark.parametrize("view", ["Position", "Flux", "Kinematics"])
def test_clusterid_legend_order_is_unchanged(view):
    # The ranking is applied in both modes; in clusterID mode it must simply
    # reproduce the groupby order that was already there.
    df = _df(True)
    order = _legend_order(build_summary_figure(df, view=view))
    assert order == sorted(order, key=float), order


def test_every_trace_of_one_cluster_shares_its_rank():
    # What makes plotly's group ordering predictable: the group's minimum rank
    # IS the cluster's rank, so the error-bar / use-in-fit / fit-line traces
    # can't drag a group somewhere else.
    df = _df(True)
    fig = build_summary_figure(df, view="Position",
                               labels=cluster_labels_for(df, True))
    by_group = {}
    for t in fig.data:
        if (t.legendgroup or "").startswith("cid_"):
            by_group.setdefault(t.legendgroup, set()).add(t.legendrank)
    assert by_group
    for grp, ranks in by_group.items():
        assert len(ranks) == 1, (grp, ranks)


def test_a_merged_cluster_sorts_on_its_lowest_feature():
    # "1+4" belongs where the reader looks for feature 1.
    labels = cluster_labels_for(_df(True), True)
    assert labels.sort_key(0) < labels.sort_key(1)
    merged = ClusterLabels(mapping={1: "1+4", 2: "2"}, noun="feature")
    assert merged.sort_key(1) < merged.sort_key(2)


def test_a_non_numeric_label_sorts_last_instead_of_raising():
    labels = ClusterLabels(mapping={1: "3", 2: "n/a"}, noun="feature")
    assert labels.sort_key(1) < labels.sort_key(2)
