"""Recommendations panel callbacks: load on source/model change + autosave.

Wires the four tabs (Source / Clusters / Epochs / Edits) to the on-disk
JSON store in `recommendations/`.

Save semantics:
- A single callback writes the whole JSON on any input change (source
  comment, cluster table, epoch table, or edits-store mutations).
- The on-disk file is keyed by (source, model, reviewer-slug).
- The save-indicator shows the file's modification timestamp.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from dash import (
    ALL, Dash, Input, Output, Patch, State, ctx, no_update, html,
)

import numpy as np

from ..auth.runtime import current_reviewer
from ..data.loader import _SOURCE_DIR_RE, load_bundle
from ..recommendations.apply import apply_recommendation
from ..recommendations.notebook_format import format_submission_text
from ..recommendations.schema import (
    ClusterFeedback, EpochFeedback, Edit, Recommendation,
)
from .numbering import LOCK_NOTE, feature_ids_active
from ..recommendations.store import (
    delete_recommendation, delete_submission, is_submitted,
    load_recommendation, load_recommendation_by_slug, lock_reason,
    recommendations_locked,
    reviewer_slug, save_recommendation, save_submitted, submitted_at,
)
from .recommendations_panel import build_cluster_rows, build_epoch_rows


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _epoch_key(epoch_val: float) -> str:
    """Stable string key for an epoch — 4 decimal digits matches the CSV."""
    return f"{float(epoch_val):.4f}"


def _recommended_to_str(rr: bool | None) -> str:
    return {True: "robust", False: "non-robust", None: ""}[rr]


def _recommended_from_str(s: str | None) -> bool | None:
    return {"robust": True, "non-robust": False}.get((s or "").lower(), None)


def _edits_to_store(rec) -> list[dict]:
    """Serialize a Recommendation's edits to the edits-store list shape."""
    return [
        {
            "op": e.op, "scope": e.scope, "epoch": e.epoch,
            "clusterID": e.clusterID, "from_id": e.from_id, "to_id": e.to_id,
            "value": e.value, "comment": e.comment,
        }
        for e in rec.edits
    ]


# A cluster is "eligible" for robustness review only if it has enough epochs
# actually used in the fit. Anything thinner than this gives noisy answers.
_ELIGIBILITY_MIN_FIT_EPOCHS = 5


def _table_for_clusters(bundle) -> list[dict]:
    """One row per *eligible* fitted clusterID in the model.

    Eligible := ≥ _ELIGIBILITY_MIN_FIT_EPOCHS rows with use_in_fit=True.
    """
    df = bundle.cluster_df
    rows: list[dict] = []
    for cid, grp in df.groupby("clusterID"):
        cid = int(cid)
        if cid < 0:
            continue
        n_fit = int(grp["use_in_fit"].astype(bool).sum())
        if n_fit < _ELIGIBILITY_MIN_FIT_EPOCHS:
            continue
        model_robust = bool(grp["robust"].iloc[0])
        rows.append({
            "clusterID": cid,
            "current_robust": "Robust" if model_robust else "Non-robust",
            # Preload the radio to the current status — the UI has no "no
            # opinion" state, so "unchanged" is how the reviewer expresses
            # "no change". Only a pick that DIFFERS from current becomes an
            # opinion / derived edit (see build_rec_from_ui_state /
            # _derived_robust_edits).
            "recommended_robust": "robust" if model_robust else "non-robust",
            "comment": "",
        })
    rows.sort(key=lambda r: r["clusterID"])
    return rows


def _derived_robust_edits(
    cluster_rows: list[dict] | None,
    no_changes: bool = False,
) -> list[dict]:
    """One synthetic edit per cluster whose recommendation flips the current status.

    Returns an empty list when the reviewer has checked "No changes suggested" —
    even if stale recommendations remain in the table.
    """
    if no_changes:
        return []
    out: list[dict] = []
    for row in cluster_rows or []:
        rec_str = (row.get("recommended_robust") or "").strip()
        if not rec_str:
            continue
        recommended = rec_str == "robust"
        current = (row.get("current_robust") or "") == "Robust"
        if recommended == current:
            continue
        out.append({
            "op": "set_robust",
            "scope": "cluster",
            "clusterID": int(row["clusterID"]),
            "value": recommended,
            "comment": (row.get("comment") or "").strip(),
            "_derived": True,
        })
    return out


# ---------------------------------------------------------------------------
# Conflict-detection helpers for the renumber action buttons
# ---------------------------------------------------------------------------


_RESERVED_IDS = {0, 999}        # core + park-overlap
_AUTO_DECONFLICT_COMMENT = "auto-deconfliction for next edit"


def _next_free_cluster_id(df, exclude: set[int]) -> int:
    """Smallest int ≥ 1 not used as a clusterID anywhere in `df`, excluding
    the reserved core/park IDs and any caller-supplied exclusions."""
    existing = set(df["clusterID"].astype(int).unique())
    existing |= _RESERVED_IDS
    existing |= set(exclude)
    i = 1
    while i in existing:
        i += 1
    return i


def _effective_df(bundle_df, edits_data):
    """Apply any already-staged edits before checking for conflicts.

    Without this, a sequence of renumbers that *would* collide (e.g.
    second edit goes to a cluster that the first edit just created)
    silently slips past the check and trips the 999-park rule at
    `mojave-apply` time. We rebuild the effective `cluster_df` from
    `bundle.cluster_df` + the pending edits so the second click sees
    the world the first click left behind.
    """
    if not edits_data:
        return bundle_df
    rec = Recommendation(source="", model="", reviewer="")
    rec.edits = [Edit(
        op=e.get("op") or "", scope=e.get("scope") or "",
        epoch=e.get("epoch"), clusterID=e.get("clusterID"),
        from_id=e.get("from_id"), to_id=e.get("to_id"),
        value=e.get("value"), comment=e.get("comment", ""),
    ) for e in edits_data]
    return apply_recommendation(bundle_df, rec)


def _detect_renumber_single_conflicts(
    df, selection: list[dict], target: int,
) -> list[float]:
    """Return sorted list of epochs where the target ID is already taken
    by some row OTHER than the one(s) being renumbered."""
    sel_keys = {(int(s["cid"]), round(float(s["epoch"]), 4))
                for s in selection}
    bad: set[float] = set()
    for s in selection:
        cid = int(s["cid"])
        if cid == target:
            continue                     # no-op renumber
        ep = round(float(s["epoch"]), 4)
        # Absolute compare — see recommendations.apply.epoch_mask for why we
        # don't use np.isclose (its default rtol=1e-5 silently bleeds in a
        # ~0.02 yr window at year 2016, wider than the inter-epoch spacing).
        em = np.abs(df["epoch"].astype(float).to_numpy() - ep) <= 1e-4
        # any row at this epoch already labeled `target` that isn't being
        # renumbered itself
        target_rows = em & (df["clusterID"] == target)
        if not target_rows.any():
            continue
        # exclude rows in the selection (the row being renamed)
        for idx in df.index[target_rows]:
            other_cid = int(df.at[idx, "clusterID"])
            other_ep = round(float(df.at[idx, "epoch"]), 4)
            if (other_cid, other_ep) in sel_keys:
                continue
            bad.add(ep)
            break
    return sorted(bad)


def _detect_renumber_all_epochs_conflicts(
    df, selection: list[dict], target: int,
) -> list[float]:
    """Return the epochs where renaming any of ``selection``'s cluster IDs
    to ``target`` would collide with an existing row that already carries
    ``target``.

    The previous version flagged *any* existence of ``target`` in the
    dataframe as a conflict, which produced false positives when the
    reviewer was deliberately merging cluster A (e.g. at epochs 1–3) into
    cluster B (e.g. at epochs 4–6) — A's and B's epochs are disjoint, so
    there is no in-epoch collision, and the deconfliction it triggered
    would have wiped B at epochs 4–6, destroying the very assignment the
    reviewer wanted to keep. We now report the *epochs* where the
    collision actually occurs, and the caller emits per-epoch
    (single-scope) deconfliction edits that only touch those epochs.
    """
    from_cids = {int(s["cid"]) for s in selection}
    if not from_cids or target in from_cids:
        return []
    # Epochs where any of the source cluster IDs live
    src_rows = df["clusterID"].astype(int).isin(from_cids)
    src_epochs = df.loc[src_rows, "epoch"].astype(float).unique()
    bad: set[float] = set()
    for ep in src_epochs:
        em = np.abs(df["epoch"].astype(float).to_numpy() - float(ep)) <= 1e-4
        if (em & (df["clusterID"] == target)).any():
            bad.add(round(float(ep), 4))
    return sorted(bad)


def _build_renumber_user_edits(
    selection: list[dict], trig: str, target: int, comment: str,
) -> list[dict]:
    """The renumber edits the user originally asked for (without
    deconfliction). Used both on the no-conflict fast-path and on the
    confirm-dialog path."""
    edits: list[dict] = []
    if trig == "apply-renumber-single-btn":
        for s in selection:
            edits.append({
                "op": "change_clusterID", "scope": "single",
                "epoch": float(s["epoch"]), "clusterID": None,
                "from_id": int(s["cid"]), "to_id": target,
                "value": None, "comment": comment,
            })
    else:                                # apply-renumber-all-btn
        for cid in sorted({int(s["cid"]) for s in selection}):
            edits.append({
                "op": "change_clusterID", "scope": "all_epochs",
                "epoch": None, "clusterID": None,
                "from_id": cid, "to_id": target,
                "value": None, "comment": comment,
            })
    return edits


def _build_deconflict_edits(
    target: int, substitute: int,
    *, single_epochs: list[float] | None = None, all_epochs: bool = False,
) -> list[dict]:
    """Edits that move existing cluster `target` out to `substitute`.

    Always returned BEFORE the user's renumber edits so by the time the
    user's edits apply, the target ID is free.
    """
    out: list[dict] = []
    if all_epochs:
        out.append({
            "op": "change_clusterID", "scope": "all_epochs",
            "epoch": None, "clusterID": None,
            "from_id": int(target), "to_id": int(substitute),
            "value": None, "comment": _AUTO_DECONFLICT_COMMENT,
        })
    else:
        for ep in (single_epochs or []):
            out.append({
                "op": "change_clusterID", "scope": "single",
                "epoch": float(ep), "clusterID": None,
                "from_id": int(target), "to_id": int(substitute),
                "value": None, "comment": _AUTO_DECONFLICT_COMMENT,
            })
    return out


def _table_for_epochs(bundle) -> list[dict]:
    """One row per distinct epoch."""
    if bundle.plotdata is not None:
        epochs = list(bundle.plotdata.epoch_info)
        return [
            {
                "epoch": str(e["epoch_name"]),
                "epoch_val": float(e["epoch_val"]),
                "comment": "",
            }
            for e in epochs
        ]
    # Fallback when reviewing a backup model (no npz).
    df = bundle.cluster_df
    return [
        {"epoch": _epoch_key(ev), "epoch_val": float(ev), "comment": ""}
        for ev in sorted(df["epoch"].unique())
    ]


def _populate_tables(bundle, rec: Recommendation) -> tuple[list[dict], list[dict]]:
    """Merge fresh model rows with the reviewer's existing comments."""
    cluster_rows = _table_for_clusters(bundle)
    for row in cluster_rows:
        cf = rec.cluster_feedback.get(str(row["clusterID"]))
        if cf is not None:
            # Only an explicit opinion (≠ None) moves the radio off its
            # preloaded current status; a comment-only feedback leaves the
            # radio at current (= no change).
            if cf.recommended_robust is not None:
                row["recommended_robust"] = _recommended_to_str(cf.recommended_robust)
            row["comment"] = cf.comment
    epoch_rows = _table_for_epochs(bundle)
    for row in epoch_rows:
        ef = rec.epoch_feedback.get(row["epoch"])
        if ef is not None:
            row["comment"] = ef.comment
    return cluster_rows, epoch_rows


def _format_edit(e: dict) -> str:
    parts = [e.get("op", "?"), f"scope={e.get('scope', '?')}"]
    for k in ("epoch", "clusterID", "from_id", "to_id", "value"):
        v = e.get(k)
        if v not in (None, ""):
            parts.append(f"{k}={v}")
    line = "  ".join(parts)
    if e.get("comment"):
        line += f"  # {e['comment']}"
    return line


def _edits_to_components(manual: list[dict], derived: list[dict]) -> list:
    if not manual and not derived:
        return [html.Div("(no edits yet)",
                         style={"color": "#999", "fontStyle": "italic"})]
    out: list = []
    # Manual edits come first, with [remove] buttons indexed into the store.
    for i, e in enumerate(manual or []):
        out.append(
            html.Div(
                [
                    html.Span(_format_edit(e),
                              style={"fontFamily": "ui-monospace, monospace",
                                     "fontSize": "0.85em"}),
                    html.Button(
                        "remove",
                        id={"type": "remove-edit", "index": i},
                        n_clicks=0,
                        style={"marginLeft": "1em", "fontSize": "0.75em",
                               "padding": "0.1em 0.6em"},
                    ),
                ],
                style={"display": "flex", "alignItems": "center",
                       "padding": "0.25em 0", "borderBottom": "1px dashed #eee"},
            )
        )
    # Derived edits are read-only — to undo one, change the Clusters tab.
    for e in derived or []:
        out.append(
            html.Div(
                [
                    html.Span(_format_edit(e),
                              style={"fontFamily": "ui-monospace, monospace",
                                     "fontSize": "0.85em"}),
                    html.Span(" (from Clusters tab)",
                              style={"color": "#888", "fontStyle": "italic",
                                     "fontSize": "0.8em", "marginLeft": "0.75em"}),
                ],
                style={"display": "flex", "alignItems": "center",
                       "padding": "0.25em 0", "borderBottom": "1px dashed #eee",
                       "background": "#fafafa"},
            )
        )
    return out


def build_rec_from_ui_state(
    *, source: str, model: str, reviewer: str,
    source_comment: str | None,
    no_robustness_changes: bool,
    cluster_rows: list[dict] | None,
    epoch_rows: list[dict] | None,
    edits: list[dict] | None,
) -> Recommendation:
    rec = Recommendation(source=source, model=model, reviewer=reviewer)
    rec.source_comment = (source_comment or "").strip()
    rec.no_robustness_changes = bool(no_robustness_changes)
    for row in cluster_rows or []:
        cid = str(row.get("clusterID"))
        comment = (row.get("comment") or "").strip()
        # The radio is preloaded to the current status, so it always carries a
        # value; an opinion is recorded only when it DIFFERS from current
        # (otherwise rr=None = "no opinion", matching the old "—" default).
        recommended = _recommended_from_str(row.get("recommended_robust"))
        current = (row.get("current_robust") or "") == "Robust"
        rr = recommended if (recommended is not None and recommended != current) \
            else None
        if rr is not None or comment:
            rec.cluster_feedback[cid] = ClusterFeedback(
                recommended_robust=rr, comment=comment,
            )
    for row in epoch_rows or []:
        ek = row.get("epoch")
        comment = (row.get("comment") or "").strip()
        if ek and comment:
            rec.epoch_feedback[ek] = EpochFeedback(comment=comment)
    for e in edits or []:
        rec.edits.append(Edit(
            op=e.get("op") or "",
            scope=e.get("scope") or "",
            epoch=e.get("epoch"),
            clusterID=e.get("clusterID"),
            from_id=e.get("from_id"),
            to_id=e.get("to_id"),
            value=e.get("value"),
            comment=e.get("comment", ""),
        ))
    return rec


def _cluster_rows_from_components(
    radio_vals, radio_ids, comment_vals, comment_ids,
) -> list[dict]:
    """Reconstruct the ``cluster-feedback-table`` store shape
    ([{clusterID, current_robust, recommended_robust, comment}]) from the live
    Robustness-tab components. The radio id carries the cluster's current status
    (``cur``) so the store keeps the baseline the derived-edit / build_rec logic
    compares against. Shared by the store bridge and the submit handler (which
    reads live values to dodge the unblurred-comment race — see Epoch Notes)."""
    comments = {int(i["cid"]): (v or "")
                for i, v in zip(comment_ids or [], comment_vals or [])}
    rows: list[dict] = []
    for i, v in zip(radio_ids or [], radio_vals or []):
        cid = int(i["cid"])
        rows.append({
            "clusterID": cid,
            "current_robust": "Robust" if i.get("cur") == "robust" else "Non-robust",
            "recommended_robust": v or "",
            "comment": comments.get(cid, ""),
        })
    rows.sort(key=lambda r: r["clusterID"])
    return rows


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def register(
    app: Dash, *,
    results_dir: Path,
    recommendations_dir: Path,
    reviewer: str,
    admin: bool = False,
) -> None:

    # ---- 1) Load on source/model change ----------------------------------
    # Where the data comes from:
    #   - "current"          : reviewer's own JSON at <recs>/<src>/current/<own>.json
    #   - "backup_NNN"       : blank panel (recommendations only valid against current)
    #   - "rec:<slug>"       : that reviewer's JSON at <recs>/<src>/current/<slug>.json
    @app.callback(
        Output("source-comment", "value"),
        Output("cluster-feedback-rows", "children"),
        Output("epoch-feedback-rows", "children"),
        Output("edits-store", "data"),
        Output("save-indicator", "children"),
        Output("no-changes-checkbox", "value"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
    )
    def _load_for_source(source_folder: str | None, model_key: str | None):
        if not source_folder or not model_key:
            return "", build_cluster_rows([]), build_epoch_rows([]), [], "", []
        # rec:<slug> — show slug's review (read-only is enforced elsewhere).
        if model_key.startswith("rec:"):
            slug = model_key[4:]
            bundle = load_bundle(source_folder, "current")
            rec = load_recommendation_by_slug(
                recommendations_dir, bundle.source.source, "submitted", slug,
            )
            if rec is None:
                # Stale dropdown entry — file was removed. Show a hint.
                return ("", build_cluster_rows([]), build_epoch_rows([]), [],
                        f"Could not find recommendation for {slug}.", [])
            cluster_rows, epoch_rows = _populate_tables(bundle, rec)
            edits_data = [
                {
                    "op": e.op, "scope": e.scope, "epoch": e.epoch,
                    "clusterID": e.clusterID, "from_id": e.from_id, "to_id": e.to_id,
                    "value": e.value, "comment": e.comment,
                }
                for e in rec.edits
            ]
            msg = f"Viewing {slug}'s review · saved {rec.updated_at}"
            checkbox = ["yes"] if rec.no_robustness_changes else []
            return (rec.source_comment, build_cluster_rows(cluster_rows),
                    build_epoch_rows(epoch_rows), edits_data, msg, checkbox)

        # Any other non-current model (backup_NNN, alt_model_NNN) doesn't accept
        # recommendations — show an empty panel using current's cluster list so
        # the layout doesn't go blank.
        if model_key != "current":
            bundle = load_bundle(source_folder, "current")
            cluster_rows, epoch_rows = _populate_tables(
                bundle, Recommendation(source=bundle.source.source,
                                       model=model_key,
                                       reviewer=current_reviewer(reviewer)),
            )
            return "", build_cluster_rows(cluster_rows), \
                   build_epoch_rows(epoch_rows), [], \
                   "Recommendations are only made against the current model.", []

        # Default: model=="current".
        bundle = load_bundle(source_folder, model_key)
        rec = load_recommendation(
            recommendations_dir, bundle.source.source, model_key,
            current_reviewer(reviewer),
        )
        cluster_rows, epoch_rows = _populate_tables(bundle, rec)
        edits_data = [
            {
                "op": e.op, "scope": e.scope, "epoch": e.epoch,
                "clusterID": e.clusterID, "from_id": e.from_id, "to_id": e.to_id,
                "value": e.value, "comment": e.comment,
            }
            for e in rec.edits
        ]
        msg = f"Loaded {rec.updated_at}" if rec.updated_at else "New review"
        checkbox = ["yes"] if rec.no_robustness_changes else []
        return (rec.source_comment, build_cluster_rows(cluster_rows),
                build_epoch_rows(epoch_rows), edits_data, msg, checkbox)

    # ---- 1b) Epoch comments: bridge the per-epoch textareas -> the
    #      ``epoch-feedback-table`` store that every consumer (autosave /
    #      submit / build_rec_from_ui_state) reads. The store mirrors the old
    #      DataTable's ``.data`` shape ([{epoch, comment}]) so no consumer
    #      changed. The textareas are debounce=True (commit on blur/Enter), so
    #      this fires on blur — same cadence the DataTable committed at — not
    #      per keystroke. Keyed on n_blur (commit on blur) + fires on creation
    #      (load/reset rebuild the textareas), reading the current values via
    #      State. Sole writer of the store.
    @app.callback(
        Output("epoch-feedback-table", "data"),
        Input({"type": "epoch-comment", "epoch": ALL}, "n_blur"),
        State({"type": "epoch-comment", "epoch": ALL}, "value"),
        State({"type": "epoch-comment", "epoch": ALL}, "id"),
    )
    def _sync_epoch_store(_blurs, values, ids):
        return [{"epoch": i["epoch"], "comment": (v or "")}
                for i, v in zip(ids, values)]

    # ---- 1c) Robustness rows -> the ``cluster-feedback-table`` store. Same
    #      bridge pattern as the epoch comments: the rendered radios + comment
    #      textareas are the source of truth, this callback mirrors them into
    #      the store every consumer reads. The radio value is an Input (commit
    #      immediately on click); the comment commits on blur (n_blur Input,
    #      value via State) so typing stays purely client-side. Fires on
    #      creation too, so load / resync / reset (which rebuild the rows)
    #      repopulate the store. Sole writer of the store.
    @app.callback(
        Output("cluster-feedback-table", "data"),
        Input({"type": "robust-radio", "cid": ALL, "cur": ALL}, "value"),
        Input({"type": "cluster-comment", "cid": ALL}, "n_blur"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "id"),
        State({"type": "cluster-comment", "cid": ALL}, "value"),
        State({"type": "cluster-comment", "cid": ALL}, "id"),
    )
    def _sync_cluster_store(radio_vals, _blurs, radio_ids, comment_vals,
                            comment_ids):
        return _cluster_rows_from_components(
            radio_vals, radio_ids, comment_vals, comment_ids)

    # ---- 1d) Live row highlight: soft-red a Robustness row whenever its pick
    #      differs from the cluster's current status (encoded in the radio id's
    #      ``cur``). Clientside so it tracks every click without a server hop;
    #      builds a cid->changed map so it's robust to pattern-match ordering.
    #      Colours mirror ``recommendations_panel._cluster_row_style``.
    app.clientside_callback(
        """
        function(radioVals, radioIds, rowIds) {
            var changed = {};
            (radioIds || []).forEach(function (id, i) {
                changed[id.cid] = (radioVals[i] || "") !== id.cur && id.cid !== 0;
            });
            var base = {display: "flex", gap: "0.4em", alignItems: "center",
                        padding: "2px 4px", fontSize: "0.9em",
                        borderRadius: "3px"};
            return (rowIds || []).map(function (id) {
                var s = Object.assign({}, base);
                s.backgroundColor = changed[id.cid] ? "#fff5f5" : "transparent";
                return s;
            });
        }
        """,
        Output({"type": "robust-row", "cid": ALL}, "style"),
        Input({"type": "robust-radio", "cid": ALL, "cur": ALL}, "value"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "id"),
        State({"type": "robust-row", "cid": ALL}, "id"),
    )

    # ---- 2) Render the edits list (manual store + derived from clusters) -
    @app.callback(
        Output("edits-list", "children"),
        Input("edits-store", "data"),
        Input("cluster-feedback-table", "data"),
        Input("no-changes-checkbox", "value"),
    )
    def _render_edits(manual_edits, cluster_rows, no_changes_val):
        no_changes = bool(no_changes_val)
        derived = _derived_robust_edits(cluster_rows, no_changes=no_changes)
        return _edits_to_components(manual_edits or [], derived)

    # ---- 3) Remove a manual edit (pattern-matching id) -------------------
    @app.callback(
        Output("edits-store", "data", allow_duplicate=True),
        Input({"type": "remove-edit", "index": ALL}, "n_clicks"),
        State("edits-store", "data"),
        prevent_initial_call=True,
    )
    def _remove_edit(_clicks, current):
        trig = ctx.triggered_id
        if not trig or not isinstance(trig, dict):
            return no_update
        # Ignore the initial-fire where n_clicks==0 for every button.
        if not any(_clicks or []):
            return no_update
        idx = trig["index"]
        if not current or idx >= len(current):
            return no_update
        return current[:idx] + current[idx + 1:]

    # ---- 4b) Selection-driven actions ------------------------------------
    # Show / hide the action band, the no-selection note, and the summary
    # line in one go so they're always consistent.
    @app.callback(
        Output("selection-actions", "style"),
        Output("selection-summary", "children"),
        Output("no-selection-note", "style"),
        Input("selection-store", "data"),
    )
    def _selection_visibility(selection):
        base = {
            "padding": "0.5em 0.75em",
            "background": "#f0f7ff",
            "borderBottom": "1px solid #d6e8f7",
            "borderTop": "1px solid #d6e8f7",
            "marginBottom": "0.5em",
        }
        note_visible = {"padding": "0.75em 0.75em 0.5em",
                        "color": "#666", "fontStyle": "italic", "fontSize": "0.9em"}
        note_hidden = {**note_visible, "display": "none"}
        sel = selection or []
        if not sel:
            return {**base, "display": "none"}, "", note_visible
        cids = sorted({int(s["cid"]) for s in sel})
        epochs = sorted({round(float(s["epoch"]), 4) for s in sel})
        cid_label = ", ".join(str(c) for c in cids[:8])
        if len(cids) > 8:
            cid_label += f", …(+{len(cids) - 8})"
        epoch_label = ", ".join(f"{e:.4f}" for e in epochs[:6])
        if len(epochs) > 6:
            epoch_label += f", …(+{len(epochs) - 6})"
        summary = (f"{len(sel)} point(s) selected · clusters {{{cid_label}}} "
                   f"· epochs {{{epoch_label}}}")
        return {**base, "display": "block"}, summary, note_hidden

    # Apply a selection action -> append edit(s) to the manual edits store.
    # The Comment input above the action buttons becomes the `comment` field
    # on every edit produced by this click. For renumber actions we ALSO
    # check for "target cluster already in use in some epoch" collisions
    # and route the user through a confirmation dialog if so — see
    # _confirm_conflict_action / _cancel_conflict_action below.
    @app.callback(
        Output("edits-store", "data", allow_duplicate=True),
        Output("selection-action-hint", "children"),
        Output("selection-comment", "value"),
        Output("pending-conflict-action", "data", allow_duplicate=True),
        Output("conflict-confirm", "message"),
        Output("conflict-confirm", "displayed"),
        Output("selection-store", "data", allow_duplicate=True),
        Input("apply-uif-single-btn", "n_clicks"),
        Input("apply-uif-epoch-btn", "n_clicks"),
        Input("apply-renumber-single-btn", "n_clicks"),
        Input("apply-renumber-all-btn", "n_clicks"),
        State("selection-store", "data"),
        State("renumber-to-id", "value"),
        State("selection-comment", "value"),
        State("edits-store", "data"),
        State("source-picker", "value"),
        State("model-picker", "value"),
        State("uif-value", "value"),
        prevent_initial_call=True,
    )
    def _apply_selection_action(
        _a, _b, _c, _d, selection, to_id, comment, current_edits,
        source_folder, model_key, uif_value_str,
    ):
        # Return shape: (edits, hint, comment, pending, conflict_msg,
        #                conflict_displayed, selection)
        # ``selection=[]`` clears the gold halos after a successful edit
        # so the reviewer can't accidentally re-apply to the same points
        # on a second button click. The conflict-pending path leaves
        # selection untouched — the confirm/cancel callbacks own clearing
        # it.
        trig = ctx.triggered_id
        if not trig:
            return (no_update,) * 7
        sel = selection or []
        if not sel:
            return (no_update, "Selection is empty.", no_update,
                    no_update, no_update, no_update, no_update)
        cmt = (comment or "").strip()

        # ---- Non-renumber paths (no conflict possible) ------------------
        if trig in ("apply-uif-single-btn", "apply-uif-epoch-btn"):
            uif_value = (uif_value_str or "false").lower() == "true"
            new_edits: list[dict] = []
            if trig == "apply-uif-single-btn":
                for s in sel:
                    new_edits.append({
                        "op": "set_use_in_fit", "scope": "single",
                        "epoch": float(s["epoch"]), "clusterID": int(s["cid"]),
                        "from_id": None, "to_id": None,
                        "value": uif_value, "comment": cmt,
                    })
                msg = f"Added {len(new_edits)} use_in_fit={uif_value} edit(s)."
            else:
                epochs = sorted({round(float(s["epoch"]), 4) for s in sel})
                for e in epochs:
                    new_edits.append({
                        "op": "set_use_in_fit", "scope": "epoch",
                        "epoch": float(e), "clusterID": None,
                        "from_id": None, "to_id": None,
                        "value": uif_value, "comment": cmt,
                    })
                msg = f"Added {len(new_edits)} whole-epoch use_in_fit={uif_value} edit(s)."
            return ((current_edits or []) + new_edits, msg, "",
                    None, no_update, no_update, [])

        # ---- Renumber paths --------------------------------------------
        if to_id is None:
            return (no_update, "Enter a target clusterID first.", no_update,
                    no_update, no_update, no_update, no_update)
        try:
            target = int(to_id)
        except (TypeError, ValueError):
            return (no_update, "Target clusterID must be an integer.",
                    no_update, no_update, no_update, no_update, no_update)

        user_edits = _build_renumber_user_edits(sel, trig, target, cmt)
        if not user_edits:
            return (no_update,) * 7

        # Build the effective df (base + already-staged edits) so a second
        # renumber click sees the state the first one left.
        if source_folder and model_key:
            bundle = load_bundle(source_folder,
                                 "current" if (model_key or "").startswith("rec:") else model_key)
            eff_df = _effective_df(bundle.cluster_df, current_edits or [])
        else:
            eff_df = None

        deconflict_edits: list[dict] = []
        message = ""
        if eff_df is not None:
            sel_cids = {int(s["cid"]) for s in sel}
            substitute = _next_free_cluster_id(eff_df,
                                                exclude=sel_cids | {target})
            if trig == "apply-renumber-single-btn":
                conflict_epochs = _detect_renumber_single_conflicts(
                    eff_df, sel, target,
                )
                if conflict_epochs:
                    deconflict_edits = _build_deconflict_edits(
                        target, substitute, single_epochs=conflict_epochs,
                    )
                    eps_str = ", ".join(f"{e:.4f}" for e in conflict_epochs)
                    message = (
                        f"Cluster {target} already exists at {len(conflict_epochs)} "
                        f"epoch(s) ({eps_str}) where your selection points are. "
                        f"To avoid an in-epoch ID collision, those instances will "
                        f"first be renumbered to {substitute} (the smallest unused "
                        f"ID). Then your selection becomes cluster {target}.\n\n"
                        f"Apply both changes?"
                    )
            else:  # apply-renumber-all-btn
                # Per-epoch conflict check: only epochs where both an
                # incoming from_cid AND the target currently coexist need
                # deconfliction. If A lives at epochs 1–3 and B lives at
                # epochs 4–6, no conflict — the rename is a clean merge
                # and B's existing assignment at 4–6 is preserved.
                conflict_epochs = _detect_renumber_all_epochs_conflicts(
                    eff_df, sel, target,
                )
                if conflict_epochs:
                    deconflict_edits = _build_deconflict_edits(
                        target, substitute, single_epochs=conflict_epochs,
                    )
                    eps_str = ", ".join(f"{e:.4f}" for e in conflict_epochs)
                    message = (
                        f"Cluster {target} already exists at {len(conflict_epochs)} "
                        f"epoch(s) ({eps_str}) where your selected cluster(s) "
                        f"also live. To avoid an in-epoch ID collision at "
                        f"those specific epochs, cluster {target} will first "
                        f"be moved to {substitute} there (the smallest unused "
                        f"ID); cluster {target} at other epochs stays "
                        f"untouched. Then your selection becomes cluster "
                        f"{target}.\n\n"
                        f"Apply both changes?"
                    )

        if deconflict_edits:
            # Stash the pending action; the dialog drives the actual
            # write. Selection stays so the confirm/cancel path still has
            # context.
            pending = {
                "deconflict_edits": deconflict_edits,
                "user_edits": user_edits,
            }
            return (no_update, "", no_update, pending, message, True, no_update)

        # No conflict — apply directly + clear selection.
        return ((current_edits or []) + user_edits,
                f"Added {len(user_edits)} renumber edit(s).",
                "", None, no_update, no_update, [])

    # Confirm dialog: OK -> deconflict edit(s) then user's renumber edits.
    # Clears the selection-store too, same as the no-conflict apply path,
    # so the gold halos disappear once the action lands.
    @app.callback(
        Output("edits-store", "data", allow_duplicate=True),
        Output("selection-action-hint", "children", allow_duplicate=True),
        Output("selection-comment", "value", allow_duplicate=True),
        Output("pending-conflict-action", "data", allow_duplicate=True),
        Output("selection-store", "data", allow_duplicate=True),
        Input("conflict-confirm", "submit_n_clicks"),
        State("pending-conflict-action", "data"),
        State("edits-store", "data"),
        prevent_initial_call=True,
    )
    def _confirm_conflict_action(_n, pending, current_edits):
        if not pending:
            return no_update, no_update, no_update, None, no_update
        deconflict = pending.get("deconflict_edits") or []
        user_edits = pending.get("user_edits") or []
        all_new = deconflict + user_edits
        msg = (f"Added {len(deconflict)} deconfliction + "
               f"{len(user_edits)} renumber edit(s).")
        return (current_edits or []) + all_new, msg, "", None, []

    # Confirm dialog: Cancel -> drop the pending action; no edits added.
    @app.callback(
        Output("selection-action-hint", "children", allow_duplicate=True),
        Output("pending-conflict-action", "data", allow_duplicate=True),
        Input("conflict-confirm", "cancel_n_clicks"),
        prevent_initial_call=True,
    )
    def _cancel_conflict_action(_n):
        return "Conflict resolution cancelled. No edits added.", None

    # Clear-selection button.
    @app.callback(
        Output("selection-store", "data", allow_duplicate=True),
        Output("selection-action-hint", "children", allow_duplicate=True),
        Input("clear-selection-btn", "n_clicks"),
        prevent_initial_call=True,
    )
    def _clear_selection(_n):
        return [], ""

    # ---- 4b2) Re-sync Robustness table to the visualize-effective df ----
    # Whenever the visualize checkbox toggles or the staged edits change,
    # recompute the eligible-clusters list (and each cluster's
    # "Current Robust Status") from the effective DataFrame. This makes
    # the table reflect what the visualize plots show: clusters that
    # dropped below the use_in_fit threshold disappear, newly-eligible
    # clusters appear, and current-state auto-demotions / auto-promotions
    # are visible.
    #
    # The effective df here is built from STRUCTURAL edits only
    # (change_clusterID / set_use_in_fit) — NOT from cluster_feedback —
    # so the "Current Robust Status" stays a meaningful baseline for the
    # user's Recommended Changes column to differ from. (If we folded
    # cluster_feedback into the baseline, the user's picks would
    # self-neutralize on every keystroke.)
    #
    # The carry-forward baseline is read from the LIVE Robustness components,
    # NOT from the `cluster-feedback-table` store: the store is written by the
    # `_sync_cluster_store` bridge, which is a *separate* callback, and Dash's
    # ready-callback ordering only respects Input edges (State is ignored). On
    # a source load `_load_for_source` publishes the rendered rows AND
    # `edits-store` in one response, so this callback and the bridge dispatch in
    # the same batch — meaning the store still holds the PREVIOUS source's rows
    # (or nothing at all on a fresh page load). Merging against that dropped
    # every saved robust/non-robust pick, the rebuilt radios fell back to the
    # model's current status, and autosave then wrote the wiped draft back to
    # `current/<slug>.json`. Reading the components sidesteps the round-trip
    # entirely (same reason `_do_submit` reads them live) and also picks up
    # comments that haven't been blurred yet.
    @app.callback(
        Output("cluster-feedback-rows", "children", allow_duplicate=True),
        Input("visualize-checkbox", "value"),
        Input("edits-store", "data"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "value"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "id"),
        State({"type": "cluster-comment", "cid": ALL}, "value"),
        State({"type": "cluster-comment", "cid": ALL}, "id"),
        State("source-picker", "value"),
        State("model-picker", "value"),
        prevent_initial_call=True,
    )
    def _resync_table_with_effective(
        visualize_val, edits, radio_vals, radio_ids, comment_vals, comment_ids,
        source_folder, model_key,
    ):
        if not source_folder or not model_key:
            return no_update
        current_rows = _cluster_rows_from_components(
            radio_vals, radio_ids, comment_vals, comment_ids)
        # rec:<slug> reads from the current model; backup_* uses the backup.
        effective_model = "current" if (model_key or "").startswith("rec:") else model_key
        bundle = load_bundle(source_folder, effective_model)

        if visualize_val and edits:
            # Build an edits-only Recommendation so the displayed status
            # reflects use_in_fit / change_clusterID effects + auto-eligibility,
            # but stays independent of the user's robust picks.
            transient = Recommendation(
                source=bundle.source.source, model="(transient)", reviewer="(transient)",
            )
            transient.edits = [Edit(
                op=e.get("op") or "", scope=e.get("scope") or "",
                epoch=e.get("epoch"), clusterID=e.get("clusterID"),
                from_id=e.get("from_id"), to_id=e.get("to_id"),
                value=e.get("value"), comment=e.get("comment", ""),
            ) for e in edits]
            eff_df = apply_recommendation(bundle.cluster_df, transient)
        else:
            eff_df = bundle.cluster_df

        # Build new table rows from the effective df using the same
        # eligibility filter the load callback uses.
        from dataclasses import replace as _replace
        new_rows = _table_for_clusters(_replace(bundle, cluster_df=eff_df))

        # Preserve whatever the user has already entered — by clusterID, so the
        # merge survives the eligibility-list reshuffle. Only carry forward a
        # genuine *opinion* (a pick that differed from that row's current
        # status); a pick equal to the old current is "no change" and must not
        # override the rebuilt row's (possibly changed) current preload — else
        # an auto-demoted cluster would falsely read as a recommended flip.
        user_input: dict[int, tuple[str | None, str]] = {}
        for r in (current_rows or []):
            cid = int(r.get("clusterID", -1))
            rec = r.get("recommended_robust") or ""
            cur = r.get("current_robust") or ""
            is_opinion = bool(rec) and ((rec == "robust") != (cur == "Robust"))
            user_input[cid] = (rec if is_opinion else None, r.get("comment") or "")
        for row in new_rows:
            cid = int(row["clusterID"])
            if cid in user_input:
                rec, com = user_input[cid]
                if rec is not None:
                    row["recommended_robust"] = rec
                row["comment"] = com
        return build_cluster_rows(new_rows)

    # ---- 4c) "No changes suggested" toggle: greys out the cluster rows -
    # `pointerEvents: none` makes the radios + comment fields un-clickable;
    # the opacity gives a visual cue that the rows are inactive. (Derived
    # set_robust edits are also suppressed while this is on — see
    # `_derived_robust_edits` / `build_rec_from_ui_state`.)
    @app.callback(
        Output("cluster-table-wrapper", "style"),
        Input("no-changes-checkbox", "value"),
    )
    def _toggle_no_changes(value):
        on = bool(value)
        return {"opacity": 0.45, "pointerEvents": "none"} if on else {}

    def _source_name_from_folder(folder_str: str | None) -> str | None:
        if not folder_str:
            return None
        m = _SOURCE_DIR_RE.match(Path(folder_str).name)
        return m.group("source") if m else None

    # ---- Submit Recommendation: button state, click handler, modal -------
    # Button label flips to "Resubmit Recommendation" once a submitted/
    # file exists for (source, reviewer). Style includes a hidden-when-
    # non-current state so backup_* / rec:<slug> views can't submit.
    @app.callback(
        Output("submit-recommendation-btn", "children"),
        Output("submit-recommendation-btn", "style"),
        Output("submit-status", "children"),
        Output("reset-recommendation-btn", "style"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("submit-recommendation-btn", "n_clicks"),
        # Re-evaluate when the reset dialog deletes/resets, so the label
        # flips back to "Submit" after a delete without a source/model change.
        Input("rec-reset-counter", "data"),
    )
    def _submit_button_state(source_folder, model_key, _n, _reset_counter):
        base_style = {
            "padding": "0.35em 0.9em", "fontSize": "0.9em",
            "background": "#1f77b4", "color": "white",
            "border": "none", "borderRadius": "4px", "cursor": "pointer",
        }
        reset_style = {
            "padding": "0.35em 0.9em", "fontSize": "0.9em",
            "background": "white", "color": "#555",
            "border": "1px solid #bbb", "borderRadius": "4px",
            "cursor": "pointer", "marginLeft": "0.5em",
        }
        if not source_folder or model_key != "current":
            return ("Submit Recommendation",
                    {**base_style, "display": "none"}, "",
                    {**reset_style, "display": "none"})
        source_name = _source_name_from_folder(source_folder)
        if source_name is None:
            return ("Submit Recommendation",
                    {**base_style, "display": "none"}, "",
                    {**reset_style, "display": "none"})
        if recommendations_locked(recommendations_dir, source_name,
                                  admin=admin):
            # Not open for recommendations (Stage 1/2) or closed again
            # (finalized). `_do_submit` refuses as well; hide the buttons so
            # the reviewer isn't offered an action that can't happen. The
            # panel itself states the reason (`_panel_readonly`).
            return ("Submit Recommendation",
                    {**base_style, "display": "none"}, "",
                    {**reset_style, "display": "none"})
        when = submitted_at(recommendations_dir, source_name,
                            current_reviewer(reviewer))
        if when:
            return ("Resubmit Recommendation", base_style,
                    f"Last submitted {when}", reset_style)
        return ("Submit Recommendation", base_style, "Not yet submitted",
                reset_style)

    # ---- Reset Recommendation dialog: open / cancel / apply --------------
    _modal_overlay_style = {
        "display": "block", "position": "fixed",
        "top": "0", "left": "0", "right": "0", "bottom": "0",
        "background": "rgba(0,0,0,0.4)", "zIndex": 1000, "overflow": "auto",
    }

    # Open the dialog. Disable "Reset to last submitted" (and show a note)
    # when no submission exists for this (source, reviewer).
    @app.callback(
        Output("reset-rec-modal", "style"),
        Output("reset-to-submitted-btn", "disabled"),
        Output("reset-modal-info", "children"),
        Input("reset-recommendation-btn", "n_clicks"),
        State("source-picker", "value"),
        State("model-picker", "value"),
        prevent_initial_call=True,
    )
    def _open_reset_modal(_n, source_folder, model_key):
        if not source_folder or model_key != "current":
            return no_update, no_update, no_update
        source_name = _source_name_from_folder(source_folder)
        has_sub = bool(source_name) and is_submitted(
            recommendations_dir, source_name, current_reviewer(reviewer))
        info = ("" if has_sub else
                "No submitted recommendation exists yet — only delete is "
                "available.")
        return _modal_overlay_style, (not has_sub), info

    # Cancel / close (X or Cancel button) — just hide the modal.
    @app.callback(
        Output("reset-rec-modal", "style", allow_duplicate=True),
        Input("reset-cancel-btn", "n_clicks"),
        Input("close-reset-rec-modal", "n_clicks"),
        prevent_initial_call=True,
    )
    def _close_reset_modal(_a, _b):
        return {"display": "none"}

    # Apply the chosen reset action, repopulate the panel, hide the modal,
    # and bump the reset counter (so the Submit button label re-evaluates).
    @app.callback(
        Output("source-comment", "value", allow_duplicate=True),
        Output("cluster-feedback-rows", "children", allow_duplicate=True),
        Output("epoch-feedback-rows", "children", allow_duplicate=True),
        Output("edits-store", "data", allow_duplicate=True),
        Output("no-changes-checkbox", "value", allow_duplicate=True),
        Output("save-indicator", "children", allow_duplicate=True),
        Output("reset-rec-modal", "style", allow_duplicate=True),
        Output("rec-reset-counter", "data"),
        Input("reset-to-submitted-btn", "n_clicks"),
        Input("delete-recs-btn", "n_clicks"),
        State("source-picker", "value"),
        State("model-picker", "value"),
        State("rec-reset-counter", "data"),
        prevent_initial_call=True,
    )
    def _apply_reset(_reset_n, _delete_n, source_folder, model_key, counter):
        hide = {"display": "none"}
        nu6 = (no_update,) * 6
        # Defensive: only the current model has an editable recommendation.
        if not source_folder or model_key != "current":
            return (*nu6, hide, no_update)
        source_name = _source_name_from_folder(source_folder)
        if source_name is None:
            return (*nu6, hide, no_update)
        bundle = load_bundle(source_folder, "current")
        cur = current_reviewer(reviewer)
        new_counter = int(counter or 0) + 1
        trig = ctx.triggered_id

        if trig == "reset-to-submitted-btn":
            rec = load_recommendation_by_slug(
                recommendations_dir, source_name, "submitted",
                reviewer_slug(cur),
            )
            if rec is None:
                return (*((no_update,) * 5),
                        "No submitted recommendation to reset to.",
                        hide, no_update)
            # The submission becomes the working draft again.
            rec.model = "current"
            save_recommendation(recommendations_dir, rec, model_sha=bundle.csv_sha)
            cluster_rows, epoch_rows = _populate_tables(bundle, rec)
            checkbox = ["yes"] if rec.no_robustness_changes else []
            return (rec.source_comment, build_cluster_rows(cluster_rows),
                    build_epoch_rows(epoch_rows),
                    _edits_to_store(rec), checkbox,
                    f"Reset to last submitted ({rec.updated_at})",
                    hide, new_counter)

        if trig == "delete-recs-btn":
            delete_recommendation(recommendations_dir, source_name, "current", cur)
            delete_submission(recommendations_dir, source_name, cur)
            empty = Recommendation(source=source_name, model="current",
                                   reviewer=cur)
            cluster_rows, epoch_rows = _populate_tables(bundle, empty)
            return ("", build_cluster_rows(cluster_rows),
                    build_epoch_rows(epoch_rows), [], [],
                    "Draft and submission deleted", hide, new_counter)

        return (*nu6, hide, no_update)

    # Clientside flush-pending-edits gate.
    #
    # Dash DataTable only commits an editing cell's text to its ``data``
    # prop when the cell loses focus. Without this layer, the natural
    # user flow — type a comment, click Submit immediately — leaves the
    # typed text stranded in the focused <input> and the server callback
    # below reads stale State for ``cluster-feedback-table.data``.
    #
    # The clientside callback below fires on the raw Submit-button click,
    # blurs whatever element is currently focused (which triggers
    # DataTable's onBlur → dispatch to its data prop), awaits a single
    # microtask so React applies the dispatch, and only then bumps
    # ``submit-trigger.data``. The server submit callback below listens
    # to that store instead of the raw click, so its State reads are
    # guaranteed to include the just-typed text.
    app.clientside_callback(
        """
        async function(n_clicks, current) {
            if (!n_clicks) return window.dash_clientside.no_update;
            const el = document.activeElement;
            if (el && typeof el.blur === 'function'
                && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) {
                el.blur();
            }
            // Yield once so DataTable's onBlur handler dispatches its
            // pending edit into the store before our trigger fires.
            await new Promise(function (r) { setTimeout(r, 0); });
            return (current || 0) + 1;
        }
        """,
        Output("submit-trigger", "data"),
        Input("submit-recommendation-btn", "n_clicks"),
        State("submit-trigger", "data"),
        prevent_initial_call=True,
    )

    # Click handler: build a fresh Recommendation from current UI state,
    # write it to submitted/, format the notebook text, open the modal.
    @app.callback(
        Output("submission-modal", "style"),
        Output("submission-text", "value"),
        Input("submit-trigger", "data"),
        State("source-picker", "value"),
        State("model-picker", "value"),
        State("source-comment", "value"),
        # Read the Robustness radios + comments and the epoch comments straight
        # from the live components (their value props are current client-side),
        # NOT the stores: the stores are fed by n_blur bridges — a server
        # round-trip the submit clientside's microtask yield can't await — so
        # reading a store here could drop a just-typed-but-unblurred comment.
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "value"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "id"),
        State({"type": "cluster-comment", "cid": ALL}, "value"),
        State({"type": "cluster-comment", "cid": ALL}, "id"),
        State({"type": "epoch-comment", "epoch": ALL}, "value"),
        State({"type": "epoch-comment", "epoch": ALL}, "id"),
        State("edits-store", "data"),
        State("no-changes-checkbox", "value"),
        State("numbering-checkbox", "value"),
        prevent_initial_call=True,
    )
    def _do_submit(_trigger, source_folder, model_key, source_comment,
                   radio_vals, radio_ids, cluster_comment_vals, cluster_comment_ids,
                   epoch_vals, epoch_ids, edits, no_changes_val, numbering_val):
        cluster_rows = _cluster_rows_from_components(
            radio_vals, radio_ids, cluster_comment_vals, cluster_comment_ids)
        epoch_rows = [{"epoch": i["epoch"], "comment": (v or "")}
                      for i, v in zip(epoch_ids or [], epoch_vals or [])]
        # Defensive: don't fire on non-current models (button is hidden but
        # could still be triggered by stale state).
        if not source_folder or model_key != "current":
            return no_update, no_update
        if feature_ids_active(numbering_val, source_folder, model_key):
            # Panel is locked while feature numbers are showing; refuse the
            # submission too rather than trusting pointer-events.
            return no_update, no_update
        source_name = _source_name_from_folder(source_folder)
        if source_name is None:
            return no_update, no_update
        if recommendations_locked(recommendations_dir, source_name, admin=admin):
            # Stage 1 / Stage 2 (not open yet) or finalized (closed again),
            # non-admin: refuse. The button is hidden, but a stale client or a
            # hand-rolled POST must not be able to write one either.
            return no_update, no_update
        bundle = load_bundle(source_folder, "current")
        # In token-auth mode, ``current_reviewer(reviewer)`` is the
        # logged-in user's name; in single-user mode it's the CLI value.
        # Resolve once and reuse so the JSON write and the formatted text
        # can't disagree.
        cur_reviewer = current_reviewer(reviewer)
        rec = build_rec_from_ui_state(
            source=source_name, model="current", reviewer=cur_reviewer,
            source_comment=source_comment,
            no_robustness_changes=bool(no_changes_val),
            cluster_rows=cluster_rows, epoch_rows=epoch_rows,
            edits=edits,
        )
        # Write the submission JSON.
        save_submitted(recommendations_dir, rec, model_sha=bundle.csv_sha)
        # Generate the notebook block from the same Recommendation.
        eff_df = apply_recommendation(bundle.cluster_df, rec)
        text = format_submission_text(rec, bundle.cluster_df, eff_df, cur_reviewer)
        overlay_style = {
            "display": "block", "position": "fixed",
            "top": "0", "left": "0", "right": "0", "bottom": "0",
            "background": "rgba(0,0,0,0.4)", "zIndex": 1000,
            "overflow": "auto",
        }
        return overlay_style, text

    # Close button (header X or footer "Close") — both hide the modal.
    @app.callback(
        Output("submission-modal", "style", allow_duplicate=True),
        Input("close-submission-modal", "n_clicks"),
        Input("close-submission-modal-2", "n_clicks"),
        prevent_initial_call=True,
    )
    def _close_submission_modal(_a, _b):
        return {"display": "none"}

    # Clientside "Copy text" inside the submission modal — writes the
    # textarea contents to the clipboard and flashes the button label.
    app.clientside_callback(
        """
        function(n_clicks, text) {
            if (!n_clicks) return window.dash_clientside.no_update;
            if (!text) return window.dash_clientside.no_update;
            // Modern path
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(text).catch(() => {});
            } else {
                // Fallback for non-https / older browsers
                const ta = document.createElement("textarea");
                ta.value = text;
                ta.style.position = "fixed";
                ta.style.opacity = "0";
                document.body.appendChild(ta);
                ta.select();
                try { document.execCommand("copy"); } catch (_) {}
                document.body.removeChild(ta);
            }
            // Revert the label after a short delay.
            setTimeout(() => {
                const btn = document.getElementById("copy-submission-text");
                if (btn) btn.textContent = "Copy text";
            }, 1500);
            return "Copied!";
        }
        """,
        Output("copy-submission-text", "children"),
        Input("copy-submission-text", "n_clicks"),
        State("submission-text", "value"),
        prevent_initial_call=True,
    )

    # ---- Recommendations panel read-only style ---------------------------
    # Lock the whole panel when:
    #   - the model isn't "current" (backup_* / rec:<slug> are view-only), or
    #   - the source is closed to reviewer recommendations and we're not in
    #     --admin mode: Stage 1 / Stage 2 (not open yet) or `final` (Stage 3
    #     applied, so it's closed again — see `store.LOCKED_PHASES`), or
    #   - the plots are showing featureIDs. Every edit, vote and JSON key is a
    #     clusterID, and the feature relabelling doesn't preserve the reserved
    #     ids the app branches on, so a recommendation must never be written
    #     while the reviewer is reading feature numbers. A `final` source
    #     defaults to feature IDs, so this is the usual state there; the
    #     reviewer unticks "Show cluster IDs" to edit. Reviewer decision
    #     2026-12-07.
    #
    # A dimmed panel must say why, or it reads as a bug. The note states the
    # most actionable reason: feature IDs first (the reviewer clears that one
    # themselves), else the source's closed phase (a standing fact worth
    # knowing even while viewing a backup). The model lock alone stays silent —
    # it's evident from the model picker the reviewer just changed.
    @app.callback(
        Output("recommendations-panel", "style"),
        Output("numbering-lock-note", "children"),
        Input("model-picker", "value"),
        Input("source-picker", "value"),
        Input("numbering-checkbox", "value"),
    )
    def _panel_readonly(model_key, source_folder, numbering_val):
        base = {"borderTop": "1px solid #ddd", "background": "#fafafa",
                "marginTop": "0.5em"}
        note = ""
        locked = bool(model_key and model_key != "current")
        feature_locked = feature_ids_active(
            numbering_val, source_folder, model_key)
        if feature_locked:
            locked, note = True, LOCK_NOTE
        src = _source_name_from_folder(source_folder)
        if src is not None and recommendations_locked(
            recommendations_dir, src, admin=admin):
            locked = True
            if not feature_locked:
                note = lock_reason(recommendations_dir, src, admin=admin)
        if locked:
            return {**base, "opacity": 0.7, "pointerEvents": "none"}, note
        return base, note

    # ---- 5) Autosave on any field change ---------------------------------
    # Skipped when the model isn't "current" (rec:<slug> and backup_*).
    #
    # The two feedback stores stay as Inputs (they are what makes a radio click
    # or a blurred comment trigger a save) but their *payloads* are ignored —
    # the rows are rebuilt from the live components instead, same as
    # `_do_submit` and `_resync_table_with_effective`. A source switch publishes
    # `edits-store` / `source-comment` one batch ahead of the bridge callbacks
    # that refill the stores, so a store-valued save fires once with the
    # PREVIOUS source's feedback written under the NEW source's name.
    @app.callback(
        Output("save-indicator", "children", allow_duplicate=True),
        Input("source-comment", "value"),
        Input("cluster-feedback-table", "data"),
        Input("epoch-feedback-table", "data"),
        Input("edits-store", "data"),
        Input("no-changes-checkbox", "value"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "value"),
        State({"type": "robust-radio", "cid": ALL, "cur": ALL}, "id"),
        State({"type": "cluster-comment", "cid": ALL}, "value"),
        State({"type": "cluster-comment", "cid": ALL}, "id"),
        State({"type": "epoch-comment", "epoch": ALL}, "value"),
        State({"type": "epoch-comment", "epoch": ALL}, "id"),
        State("source-picker", "value"),
        State("model-picker", "value"),
        State("numbering-checkbox", "value"),
        prevent_initial_call=True,
    )
    def _autosave(source_comment, _cluster_store, _epoch_store, edits,
                  no_changes_val, radio_vals, radio_ids, cluster_comment_vals,
                  cluster_comment_ids, epoch_vals, epoch_ids,
                  source_folder, model_key, numbering_val):
        # pointer-events:none only stops the mouse. Refuse the write as well,
        # so a stale client can't save a recommendation that was composed
        # while feature numbers were on screen.
        if feature_ids_active(numbering_val, source_folder, model_key):
            return no_update
        cluster_rows = _cluster_rows_from_components(
            radio_vals, radio_ids, cluster_comment_vals, cluster_comment_ids)
        epoch_rows = [{"epoch": i["epoch"], "comment": (v or "")}
                      for i, v in zip(epoch_ids or [], epoch_vals or [])]
        if not source_folder or not model_key:
            return no_update
        if model_key != "current":
            # Read-only view; never save.
            return no_update
        src_name = _source_name_from_folder(source_folder)
        if src_name is not None and recommendations_locked(
            recommendations_dir, src_name, admin=admin):
            # Stage 1 / Stage 2 or finalized source, non-admin: panel is
            # locked, never save — not even a private draft.
            return no_update
        bundle = load_bundle(source_folder, model_key)
        rec = build_rec_from_ui_state(
            source=bundle.source.source, model=model_key,
            reviewer=current_reviewer(reviewer),
            source_comment=source_comment,
            no_robustness_changes=bool(no_changes_val),
            cluster_rows=cluster_rows, epoch_rows=epoch_rows,
            edits=edits,
        )
        if rec.is_empty():
            # Don't create a file just to record "nothing here"; surface
            # status anyway so the reviewer sees the autosave heartbeat.
            return "No changes yet"
        save_recommendation(recommendations_dir, rec, model_sha=bundle.csv_sha)
        when = datetime.now().strftime("%H:%M:%S")
        return f"Saved {when}"

    # =====================================================================
    # Admin-only: "Generate Apply Command" button.
    # =====================================================================
    if not admin:
        return

    from .recommendations_callbacks_admin import register_admin
    register_admin(
        app,
        results_dir=results_dir,
        recommendations_dir=recommendations_dir,
        reviewer=reviewer,
    )
