"""Dash callbacks wiring the UI to the data + plot functions."""

from __future__ import annotations

import json
import os
import re
import shlex
from datetime import date as _date
from pathlib import Path

import plotly.graph_objects as go
from dash import ALL, Dash, Input, Output, State, ctx, html, no_update

from ..auth.runtime import current_reviewer
from ..data.feature_ids import (
    cluster_labels_for, feature_ids_default_on, has_feature_ids,
)
from ..data.fits_cache import mojave_montage_url, split_source_band
from ..data.loader import (
    _SOURCE_DIR_RE, SourceRef, clear_bundle_cache, list_models, load_bundle,
)
from ..notes.audit import builder_comments_missing
from ..notes import (
    combined_markdown, notes_dir_for,
    read_note, write_note, get_section, set_section, scaffold,
    get_status, set_status, append_ledger, dated_note_entry, pending_notes_seed,
    unrecorded_notes_seed,
)
from ..plots.overlay import overlay_figure_for_epoch
from ..plots.summary import build_summary_figure
from ..recommendations.apply import (
    ELIGIBILITY_MIN_FIT, apply_recommendation, robust_inconsistencies,
    robust_ineligible,
)
from ..recommendations.aggregate import (
    build_aggregation_view, compose_aggregated, reviewer_comments_block,
    stage3_ledger_entry, stage3_no_change_ledger_entry,
)
from ..recommendations.notebook_format import (
    format_submission_text, strip_for_notes,
)
from ..recommendations.schema import Recommendation
from ..recommendations.stage3_draft import (
    delete_drafts, load_draft, save_draft,
)
from ..recommendations.store import (
    archive_considered_submissions, is_submitted, list_other_reviewer_slugs,
    load_recommendation, load_recommendation_by_slug, recommendations_locked,
    reviewer_slug, source_phase,
)
from . import recommendations_callbacks
from .numbering import (
    AGG_LOCK_NOTE, CLUSTER_MODE, feature_ids_active, model_has_feature_ids,
    wants_cluster_ids,
)
from .aggregation import build_aggregation_children
from .layout import build_source_options
from .recommendations_callbacks import build_rec_from_ui_state
from ..notes.render import _submitted_recs


def _use_feature_ids(numbering_val) -> bool:
    """Interpret the header checkbox. Whether the model actually HAS feature
    IDs is settled downstream by ``cluster_labels_for``, which falls back to
    the clusterID labelling on its own — so the figure builders need no
    second branch."""
    return not wants_cluster_ids(numbering_val)


def _collect_decisions(final_ids, final_vals, rob_reason_ids, rob_reason_vals,
                       accept_ids, accept_vals, edit_reason_ids, edit_reason_vals):
    """Parse the aggregation panel's pattern-matched inputs into plain dicts.
    Shared by the live-preview compose and the apply orchestration."""
    finals: dict[int, bool] = {}
    for i, v in zip(final_ids or [], final_vals or []):
        b = True if v == "robust" else False if v == "non-robust" else None
        if b is not None:
            finals[int(i["cid"])] = b
    rob_reasons = {int(i["cid"]): (v or "")
                   for i, v in zip(rob_reason_ids or [], rob_reason_vals or [])}
    accepted = [i["key"] for i, v in zip(accept_ids or [], accept_vals or [])
                if v and "y" in v]
    edit_reasons = {i["key"]: (v or "")
                    for i, v in zip(edit_reason_ids or [], edit_reason_vals or [])}
    return finals, rob_reasons, accepted, edit_reasons


def register_callbacks(
    app: Dash,
    *,
    results_dir: Path,
    recommendations_dir: Path,
    cache_dir: Path,
    reviewer: str,
    admin: bool = False,
    fits_data_dir: Path | None = None,
    astrometry_path: str | None = None,
    source_params_path: str | None = None,
) -> None:
    # Recommendations tab — load + autosave behavior.
    recommendations_callbacks.register(
        app,
        results_dir=results_dir,
        recommendations_dir=recommendations_dir,
        reviewer=reviewer,
        admin=admin,
    )

    # Window-N review panel (admin-only, layout renders it only with --admin).
    if admin:
        from . import nwin_callbacks
        nwin_callbacks.register(
            app,
            results_dir=results_dir,
            recommendations_dir=recommendations_dir,
            cache_dir=cache_dir,
            fits_data_dir=fits_data_dir,
        )

    # Per-source redshift table (source_run_param.csv), loaded once. Drives the
    # (1+z) host-frame Tb correction and the beta_app Kinematics hovers. Empty
    # map => every source behaves as z unknown (z=0), exactly as before.
    from ..data.source_params import (
        find_source_params, load_redshifts, redshift_for)
    _redshift_map = load_redshifts(
        find_source_params(results_dir, source_params_path))

    # Absolute astrometric core positions (astrometry_mojave.dat), loaded once.
    # Drives the "Astrometric reference" header checkbox: where a source+epoch
    # has an absolute position, (0,0) becomes the source's MEAN astrometric
    # position (fixed on the sky) instead of that epoch's own fitted core.
    # Empty map (no file) => the checkbox is disabled on every source and the
    # app behaves exactly as before.
    from ..data.astrometry import (
        apply_astrometric_reference, astrometry_for, find_astrometry_file,
        load_astrometry)
    _astrometry_path = find_astrometry_file(results_dir, astrometry_path)
    _astrometry = load_astrometry(_astrometry_path)

    # Local helpers that resolve a (source, model) pair into a possibly
    # rec-applied DataFrame, closing over recommendations_dir and the
    # reviewer-name resolver (token mode: g.reviewer; otherwise the
    # ``reviewer`` fallback captured here).
    def _effective_model_for_load(model_key: str) -> str:
        return "current" if (model_key or "").startswith("rec:") else model_key

    def _resolve_df_for_plot(
        source_folder: str, source_name: str, model_key: str,
        *, visualize_val, cluster_rows, edits, no_changes_val, agg_rec=None,
        astrometry_val=None,
    ):
        eff_key = _effective_model_for_load(model_key)
        bundle = load_bundle(source_folder, eff_key)
        df = bundle.cluster_df.copy()
        if (model_key or "").startswith("rec:"):
            slug = model_key[4:]
            # Dropdown surfaces submitted recommendations only (see
            # store.list_other_reviewer_slugs).
            rec = load_recommendation_by_slug(
                recommendations_dir, source_name, "submitted", slug,
            )
            if rec is not None:
                df = apply_recommendation(df, rec)
        elif model_key == "current":
            # Admin Stage-3 "Preview aggregated" takes precedence over the
            # reviewer's own in-progress visualize: when on, the composed
            # aggregated recommendation is what the plots show.
            if agg_rec:
                df = apply_recommendation(df, Recommendation.from_dict(agg_rec))
            elif visualize_val and not recommendations_locked(
                recommendations_dir, source_name, admin=admin):
                # The checkbox is disabled on a source this reviewer can't
                # record against (`_manage_visualize_checkbox`), but that's
                # only the UI: refuse here too, so a stale client or a
                # hand-rolled POST can't render a `current/` draft that the
                # reviewer can no longer edit and that no round will ever see.
                # Same reasoning as the feature-ID and panel locks. On a
                # finalized source such a draft is pure confusion — it looks
                # like the live model but isn't. Reviewer decision 2026-12-08.
                own_rec = build_rec_from_ui_state(
                    source=source_name, model="current",
                    reviewer=current_reviewer(reviewer),
                    source_comment=None,
                    no_robustness_changes=bool(no_changes_val),
                    cluster_rows=cluster_rows, epoch_rows=None,
                    edits=edits,
                )
                df = apply_recommendation(df, own_rec)
        # Re-reference LAST: recommendations can move the core (a
        # change_clusterID to 0 rewrites core_x/core_y for the epoch), and the
        # astrometric correction is applied on top of whatever core the
        # rendered model ends up with. A no-op when the checkbox is off or the
        # source has no astrometry.
        if astrometry_val:
            df, _info = apply_astrometric_reference(
                df, astrometry_for(_astrometry, source_name))
        return df

    # ---- ↻ Reload button -------------------------------------------------
    # Belt-and-braces fallback alongside the mtime-based invalidation in
    # data/loader.load_bundle: clicking forces a server-side cache wipe
    # AND bumps a counter that is an Input on every callback that touches
    # load_bundle, so all visible figures + dropdowns re-render with fresh
    # data. Useful when the reviewer just ran mojave-apply (or otherwise
    # edited Results/) and wants to be *sure* the displayed plots match
    # what's on disk.
    @app.callback(
        Output("reload-counter", "data"),
        Input("reload-bundles", "n_clicks"),
        State("reload-counter", "data"),
        prevent_initial_call=True,
    )
    def _bump_reload_counter(_n, current):
        clear_bundle_cache()
        return int(current or 0) + 1

    # ---- deep-link: preselect a source from ?source=<name> --------------
    # The Assignment Dashboard links each source name to /?source=<name> so a
    # reviewer can jump straight to it. On load (or any url.search change)
    # this maps the name to the matching picker option (its value is the
    # source folder path) and selects it — driving the normal source-change
    # cascade. No param ⇒ leave the layout's default selection untouched.
    @app.callback(
        Output("source-picker", "value"),
        Input("url", "search"),
        State("source-picker", "options"),
        prevent_initial_call=False,
    )
    def _deeplink_source(search, options):
        if not search:
            return no_update
        from urllib.parse import parse_qs
        name = (parse_qs(search.lstrip("?")).get("source") or [None])[0]
        if not name:
            return no_update
        for o in (options or []):
            # options carry search=<source name>; value=<folder path>
            if o.get("search") == name:
                return o["value"]
        return no_update

    # ---- live source-picker labels --------------------------------------
    # Each source label carries the per-reviewer status note (needs review /
    # review in progress / submitted) + the bracket badge ([N] / [final] …).
    # The initial layout computes them at page load (so a reviewer returning to
    # a fresh tab sees where they left off); this keeps them fresh during the
    # session when the current reviewer submits (submit-trigger), the page is
    # reloaded (reload-counter), or a Stage-3 apply lands (also bumps
    # reload-counter). The picker's value is the source folder path, which never
    # changes here, so updating only the labels preserves the current selection.
    @app.callback(
        Output("source-picker", "options"),
        Input("reload-counter", "data"),
        Input("submit-trigger", "data"),
    )
    def _refresh_source_badges(_reload_counter, _submit_trigger):
        return build_source_options(
            results_dir, recommendations_dir, current_reviewer(reviewer),
            admin=admin)

    # ---- read-only source notes panel ------------------------------------
    # Renders notes/<source>.md (Stages 1-2 + ledger) plus the live
    # open-suggestions (from the submitted recommendation JSONs). Refreshes on
    # source change, Reload, and after the current user submits.
    notes_dir = notes_dir_for(recommendations_dir)

    @app.callback(
        Output("notes-content", "children"),
        Input("source-picker", "value"),
        Input("reload-counter", "data"),
        Input("submit-trigger", "data"),
        Input("notes-saved-counter", "data"),
    )
    def _refresh_notes(source_folder, _reload_counter, _submit_trigger,
                       _notes_saved):
        src = _source_from_folder(source_folder) if source_folder else None
        if src is None:
            return ""
        return combined_markdown(notes_dir, recommendations_dir, src.source)

    # ---- admin/builder: edit the Stage 2 section of notes/<source>.md -----
    if admin:
        @app.callback(
            Output("stage2-editor", "value"),
            Input("source-picker", "value"),
            Input("reload-counter", "data"),
        )
        def _load_stage2_editor(source_folder, _reload_counter):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return ""
            md = read_note(notes_dir, src.source)
            return get_section(md, "stage2") if md else ""

        # Two explicit save buttons: "Save Stage 2 notes" marks the source
        # Stage 2 *in progress*; "Save & set Stage 2 done" marks it *done*.
        # (Per decision A the Stage 2 apply also sets a richer "done" status,
        # but the builder can mark done here directly too.)
        @app.callback(
            Output("stage2-save-status", "children"),
            Output("notes-saved-counter", "data"),
            Output("stage2-comment-warning", "style"),
            Output("stage2-comment-warning-text", "children"),
            Input("save-stage2-btn", "n_clicks"),
            Input("save-stage2-done-btn", "n_clicks"),
            State("stage2-editor", "value"),
            State("source-picker", "value"),
            State("notes-saved-counter", "data"),
            prevent_initial_call=True,
        )
        def _save_stage2(_n_prog, _n_done, content, source_folder, counter):
            hide = {"display": "none"}
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return "No source selected.", no_update, hide, ""
            done = ctx.triggered_id == "save-stage2-done-btn"
            status = "Stage 2 done" if done else "Stage 2 in progress"
            content = content or ""
            try:
                md = read_note(notes_dir, src.source)
                if md is None:
                    # No notes file yet (e.g. Step 1 was unreviewed) — scaffold one.
                    md = scaffold(src.source, src.epoch_min, src.epoch_max,
                                  status=status, stage2=content)
                else:
                    md = set_section(md, "stage2", content)
                    md = set_status(md, status)
                write_note(notes_dir, src.source, md)
            except Exception as e:  # never lose the file on a bad write
                return f"Save failed: {e}", no_update, hide, ""
            # Marking Stage 2 done opens the source for review, and the Stage-2
            # apply leaves no ledger entry — so this is the last natural moment
            # to notice the builder's own comments never made it into the prose.
            # Non-blocking: the save has already happened; the warning just
            # offers to append them.
            warn_style, warn_text = hide, ""
            if done:
                missing = builder_comments_missing(
                    recommendations_dir, src.source, current_reviewer(reviewer), md)
                if missing:
                    warn_style = _STAGE2_WARN_STYLE
                    warn_text = (
                        f"⚠ {len(missing)} of your submission's comment(s) "
                        f"are not in the notes — the Stage 2 apply won't "
                        f"record them anywhere:\n"
                        + "\n".join(f"  · {e.where}: {e.text}" for e in missing))
            from datetime import datetime, timedelta, date
            note = ""
            if done:
                # Standard: opening a source for review gives reviewers a
                # two-week window — set the target date to today + 14 days.
                from ..data.assignments import (
                    load_store, save_store, set_source_target_date)
                target = (date.today() + timedelta(days=14)).isoformat()
                try:
                    store = load_store(recommendations_dir)
                    set_source_target_date(store, src.source, target)
                    save_store(recommendations_dir, store)
                    note = f", target {target}"
                except Exception as e:
                    note = f", target-date update failed: {e}"
            return (f"Saved {datetime.now().strftime('%H:%M:%S')} "
                    f"({status}{note})",
                    int(counter or 0) + 1, warn_style, warn_text)

        # ---- Stage 2: one-click "add my missing comments to the notes" -----
        # Appends the builder's unrecorded comments to the Stage 2 section, in
        # the canonical bullet form so every later "already recorded?" check
        # (Stage-3 folding, mojave-review-audit-notes) recognizes them.
        @app.callback(
            Output("stage2-editor", "value", allow_duplicate=True),
            Output("stage2-save-status", "children", allow_duplicate=True),
            Output("stage2-comment-warning", "style", allow_duplicate=True),
            Output("notes-saved-counter", "data", allow_duplicate=True),
            Input("stage2-add-comments-btn", "n_clicks"),
            State("stage2-editor", "value"),
            State("source-picker", "value"),
            State("notes-saved-counter", "data"),
            prevent_initial_call=True,
        )
        def _stage2_add_comments(_n, content, source_folder, counter):
            hide = {"display": "none"}
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return no_update, "No source selected.", no_update, no_update
            try:
                md = read_note(notes_dir, src.source)
                missing = builder_comments_missing(
                    recommendations_dir, src.source,
                    current_reviewer(reviewer), md)
                if not missing:
                    return no_update, "Nothing to add.", hide, no_update
                body = (content or "").rstrip()
                block = "\n".join(e.line for e in missing)
                body = (f"{body}\n\nComments from the baseline submission:\n"
                        f"{block}").lstrip()
                if md is None:
                    md = scaffold(src.source, src.epoch_min, src.epoch_max,
                                  status="Stage 2 done", stage2=body)
                else:
                    md = set_section(md, "stage2", body)
                write_note(notes_dir, src.source, md)
            except Exception as e:
                return no_update, f"Add failed: {e}", no_update, no_update
            return (body, f"Added {len(missing)} comment(s) to Stage 2.",
                    hide, int(counter or 0) + 1)

        # ---- Stage 2: seed the notes editor from the builder's own
        #      submission summary (cleaned for markdown) -------------------
        @app.callback(
            Output("stage2-editor", "value", allow_duplicate=True),
            Output("stage2-save-status", "children", allow_duplicate=True),
            Input("seed-stage2-summary-btn", "n_clicks"),
            State("source-picker", "value"),
            prevent_initial_call=True,
        )
        def _seed_stage2_from_summary(_n, source_folder):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return no_update, "No source selected."
            cur = current_reviewer(reviewer)
            # Prefer the submitted snapshot (what the baseline apply targets);
            # fall back to the in-progress current draft.
            rec = None
            if is_submitted(recommendations_dir, src.source, cur):
                rec = load_recommendation_by_slug(
                    recommendations_dir, src.source, "submitted", reviewer_slug(cur))
            if rec is None:
                rec = load_recommendation(
                    recommendations_dir, src.source, "current", cur)
            try:
                base_df = load_bundle(source_folder, "current").cluster_df
                eff_df = apply_recommendation(base_df, rec)
                text = strip_for_notes(
                    format_submission_text(rec, base_df, eff_df, cur))
            except Exception as e:
                return no_update, f"Seed failed: {e}"
            return text, "Seeded from submission summary (edit, then Save)."

        def _clear_note_draft(source: str, admin: str) -> None:
            """Drop the drafted note prose, keeping the decisions. Used when the
            box's content stops being in-progress: appended to the ledger, or
            thrown away by an explicit reseed."""
            draft = load_draft(recommendations_dir, source, admin)
            if not draft.note_text:
                return
            draft.source, draft.admin = source, admin
            draft.note_text = ""
            try:
                save_draft(recommendations_dir, draft)
            except OSError:
                pass  # a draft is a convenience; never fail the render over it

        # ---- Stage 3: dated-note box — seed from pending reviewer comments -
        # A hand-trimmed note is in-progress Stage-3 work like any decision, so
        # the saved draft wins over a fresh seed: re-seeding on every source
        # switch is exactly what threw the admin's edits away. "↻ Reseed from
        # submissions" is the explicit way back to the generated text — it is
        # the one trigger that ignores the draft (and is documented as
        # "discards edits").
        @app.callback(
            Output("stage3-note-input", "value"),
            Input("source-picker", "value"),
            Input("reseed-stage3-note-btn", "n_clicks"),
            Input("submit-trigger", "data"),
            Input("reload-counter", "data"),
        )
        def _seed_stage3_note(source_folder, _reseed_n, _submit_trigger,
                              _reload_counter):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return ""
            admin = current_reviewer(reviewer)
            if ctx.triggered_id != "reseed-stage3-note-btn":
                saved = load_draft(recommendations_dir, src.source,
                                   admin).note_text
                if saved.strip():
                    return saved
            else:
                # Reseeding replaces the box programmatically, which fires no
                # blur — so clear the drafted prose here, or the next visit
                # would restore the very text the admin just discarded.
                _clear_note_draft(src.source, admin)
            return pending_notes_seed(recommendations_dir, src.source)

        # ---- Stage 3: dated-note box — append to the ledger ----------------
        @app.callback(
            Output("stage3-note-status", "children"),
            Output("notes-saved-counter", "data", allow_duplicate=True),
            Output("stage3-note-input", "value", allow_duplicate=True),
            Input("add-stage3-note-btn", "n_clicks"),
            State("stage3-note-input", "value"),
            State("source-picker", "value"),
            State("notes-saved-counter", "data"),
            prevent_initial_call=True,
        )
        def _add_stage3_note(_n, text, source_folder, counter):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return "No source selected.", no_update, no_update
            if not (text or "").strip():
                return "Nothing to add.", no_update, no_update
            today = _date.today().isoformat()
            entry = dated_note_entry(today, current_reviewer(reviewer), text)
            try:
                md = read_note(notes_dir, src.source)
                if md is None:
                    md = scaffold(src.source, src.epoch_min, src.epoch_max)
                md = append_ledger(md, entry)
                write_note(notes_dir, src.source, md)
            except Exception as e:
                return f"Add failed: {e}", no_update, no_update
            # Appended to the ledger: the box is cleared below, so the draft
            # must be too or the next visit would resurrect the note that was
            # already recorded.
            _clear_note_draft(src.source, current_reviewer(reviewer))
            from datetime import datetime
            return (f"Added {datetime.now().strftime('%H:%M:%S')}.",
                    int(counter or 0) + 1, "")

        # ---- Stage 3 panel visibility: only once Stage 2 is done -----------
        # Pre-baseline (stage1 / stage2 phases) the Stage-3 box is hidden so it
        # can't be confused with the Stage-2 baseline apply; from Stage-2-done
        # onward (open / final) it is shown. Pairs with the baseline-apply
        # button's stage-gating in recommendations_callbacks_admin.
        @app.callback(
            Output("agg-details", "style"),
            Input("source-picker", "value"),
            Input("reload-counter", "data"),
        )
        def _toggle_agg_panel(source_folder, _reload_counter):
            base = {"borderBottom": "1px solid #ddd", "background": "#f7f9fb"}
            src = _source_from_folder(source_folder) if source_folder else None
            phase = source_phase(recommendations_dir, src.source) if src else "open"
            if phase in ("stage1", "stage2"):
                return {**base, "display": "none"}
            return base

        # ---- Stage 3 aggregation: build the admin panel for the source ----
        # Rebuilds whenever the source changes, the page reloads, or a new
        # submission lands (submit-trigger). Stashes the per-key edit dicts in
        # agg-view-store so _compose_agg can reconstruct accepted edits.
        @app.callback(
            Output("agg-panel-body", "children"),
            Output("agg-view-store", "data"),
            Input("source-picker", "value"),
            Input("reload-counter", "data"),
            Input("submit-trigger", "data"),
        )
        def _build_agg_panel(source_folder, _reload_counter, _submit_trigger):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return build_aggregation_children(
                    build_aggregation_view("", [], None)), None
            recs = _submitted_recs(recommendations_dir, src.source)
            try:
                current_df = load_bundle(source_folder, "current").cluster_df
            except Exception:
                current_df = None
            view = build_aggregation_view(src.source, recs, current_df)
            # Restore this admin's in-progress decisions. Keys for rows that no
            # longer exist (a vote withdrawn, an edit re-keyed) are ignored by
            # the renderer, so a changed submission set degrades to "the rows
            # that still exist keep their picks".
            draft = load_draft(recommendations_dir, src.source,
                               current_reviewer(reviewer))
            children = build_aggregation_children(view, draft)
            # When the source is already finalized and there are no open
            # submissions, the empty panel can read as "broken". Make it clear
            # the panel is just waiting for a follow-up round.
            if not recs and source_phase(recommendations_dir, src.source) == "final":
                md = read_note(notes_dir, src.source)
                status = get_status(md) if md else ""
                # Prepend the hint, flattened — `[hint, children]` would nest the
                # children list, and a nested list inside a `children` array is a
                # raw component-dict React can't render (error #31, "use an array
                # instead"). Since the first source on load can be `final`, that
                # crashed the whole admin render on startup.
                children = [html.Div(
                    f"✓ {status or 'Finalized'}. New reviewer submissions will "
                    f"appear here for a follow-up Stage 3 run.",
                    style={"fontSize": "0.85em", "color": "#777",
                           "padding": "0.5em 0"},
                ), *children]
            return children, view.store_payload()

        # ---- Stage 3 aggregation: compose decisions -> preview rec --------
        # Collects every per-decision input, composes the aggregated
        # Recommendation, and publishes it to agg-preview-rec (which the
        # summary + overlay callbacks consume) only while "Preview aggregated"
        # is ticked. The composed rec + reasons are what build-step #4's Apply
        # will consume.
        @app.callback(
            Output("agg-preview-rec", "data"),
            Output("agg-summary", "children"),
            Input({"type": "agg-rob-final", "cid": ALL}, "value"),
            Input({"type": "agg-rob-reason", "cid": ALL}, "value"),
            Input({"type": "agg-edit-accept", "key": ALL}, "value"),
            Input({"type": "agg-edit-reason", "key": ALL}, "value"),
            Input("agg-preview-toggle", "value"),
            State({"type": "agg-rob-final", "cid": ALL}, "id"),
            State({"type": "agg-rob-reason", "cid": ALL}, "id"),
            State({"type": "agg-edit-accept", "key": ALL}, "id"),
            State({"type": "agg-edit-reason", "key": ALL}, "id"),
            State("agg-view-store", "data"),
            State("source-picker", "value"),
        )
        def _compose_agg(final_vals, rob_reason_vals, accept_vals, edit_reason_vals,
                         preview_val, final_ids, rob_reason_ids, accept_ids,
                         edit_reason_ids, store_payload, source_folder):
            finals, rob_reasons, accepted, edit_reasons = _collect_decisions(
                final_ids, final_vals, rob_reason_ids, rob_reason_vals,
                accept_ids, accept_vals, edit_reason_ids, edit_reason_vals)
            src = _source_from_folder(source_folder) if source_folder else None
            source_name = (store_payload or {}).get("source") or (src.source if src else "")
            rec = compose_aggregated(
                source_name, current_reviewer(reviewer),
                robustness_finals=finals, robustness_reasons=rob_reasons,
                accepted_edit_keys=accepted, edit_reasons=edit_reasons,
                store_payload=store_payload or {},
            )
            on = bool(preview_val) and "on" in preview_val
            summary = (f"{len(finals)} robustness decision"
                       f"{'' if len(finals) == 1 else 's'} · "
                       f"{len(accepted)} edit{'' if len(accepted) == 1 else 's'} accepted"
                       f" · preview {'ON' if on else 'off'}")
            preview = rec.to_dict() if (on and not rec.is_empty()) else None
            return preview, summary

        # ---- Stage 3 panel read-only while feature IDs are showing --------
        # Same rule as the reviewer panel: the Final picks and Accept boxes are
        # clusterID-keyed decisions, so they must not be made against numbers
        # that aren't the ones being stored. A `final` source opens in
        # feature-ID mode by default, so this is the normal state on exactly
        # the sources Stage 3 runs on — hence the stated reason rather than a
        # silently dimmed panel.
        #
        # The 📝 dated-note box below is deliberately NOT locked: it writes
        # prose into notes/<source>.md, not a decision, and blocking
        # note-keeping would be a surprising side effect of a display toggle.
        @app.callback(
            Output("agg-controls-row", "style"),
            Output("agg-panel-body", "style"),
            Output("agg-numbering-lock-note", "children"),
            Input("numbering-checkbox", "value"),
            Input("source-picker", "value"),
            Input("model-picker", "value"),
        )
        def _agg_readonly(numbering_val, source_folder, model_key):
            controls = {"padding": "0.2em 1.25em 0.4em", "display": "flex",
                        "alignItems": "center", "flexWrap": "wrap"}
            body = {"padding": "0.1em 1.25em 1em",
                    "maxHeight": "46vh", "overflowY": "auto"}
            if not feature_ids_active(numbering_val, source_folder, model_key):
                return controls, body, ""
            lock = {"opacity": 0.7, "pointerEvents": "none"}
            return {**controls, **lock}, {**body, **lock}, AGG_LOCK_NOTE

        # ---- Stage 3 aggregation: autosave the in-progress decisions -------
        # The panel's rows are rebuilt from scratch on every source change, ↻
        # Reload and new submission, so without this every pick lives only in
        # the rendered components and dies with them. Persist them to
        # <recs>/<source>/stage3/draft_<admin>.json; _build_agg_panel reads it
        # back, which is what makes the decisions survive a model switch, a
        # source switch and a restart.
        #
        # Dropdown / checkbox changes save immediately; the free-text reasons
        # commit on BLUR (n_blur) rather than per keystroke — the same
        # commit-on-blur the recommendations panel uses for comments, and the
        # reason a blurred value is read from State.
        #
        # Only picks that DIFFER from the panel's computed default are stored
        # (see AggregationView.store_payload's rob_defaults), so just opening a
        # source never leaves a draft file behind.
        @app.callback(
            Output("agg-draft-status", "children"),
            Input({"type": "agg-rob-final", "cid": ALL}, "value"),
            Input({"type": "agg-edit-accept", "key": ALL}, "value"),
            Input({"type": "agg-rob-reason", "cid": ALL}, "n_blur"),
            Input({"type": "agg-edit-reason", "key": ALL}, "n_blur"),
            State({"type": "agg-rob-final", "cid": ALL}, "id"),
            State({"type": "agg-rob-reason", "cid": ALL}, "value"),
            State({"type": "agg-rob-reason", "cid": ALL}, "id"),
            State({"type": "agg-edit-accept", "key": ALL}, "id"),
            State({"type": "agg-edit-reason", "key": ALL}, "value"),
            State({"type": "agg-edit-reason", "key": ALL}, "id"),
            State("agg-view-store", "data"),
            State("numbering-checkbox", "value"),
            State("source-picker", "value"),
            State("model-picker", "value"),
            prevent_initial_call=True,
        )
        def _autosave_agg_draft(final_vals, accept_vals, _rob_blurs, _edit_blurs,
                                final_ids, rob_reason_vals, rob_reason_ids,
                                accept_ids, edit_reason_vals, edit_reason_ids,
                                store_payload, numbering_val, source_folder,
                                model_key):
            # pointer-events:none is cosmetic; refuse the write too, so a
            # stale client or a crafted request can't persist decisions made
            # against feature numbers.
            if feature_ids_active(numbering_val, source_folder, model_key):
                return no_update
            # The source comes from agg-view-store, NOT source-picker: the
            # store is published in the same response as the children these
            # inputs belong to, so it always names the source whose rows are
            # actually on screen.
            source = (store_payload or {}).get("source") or ""
            if not source:
                return no_update
            defaults = (store_payload or {}).get("rob_defaults") or {}
            finals = {}
            for i, v in zip(final_ids or [], final_vals or []):
                cid = str(i["cid"])
                if (v or "") != defaults.get(cid, ""):
                    finals[cid] = v or ""
            admin = current_reviewer(reviewer)
            draft = load_draft(recommendations_dir, source, admin)
            draft.source, draft.admin = source, admin
            draft.robustness_finals = finals
            draft.robustness_reasons = {
                str(i["cid"]): (v or "")
                for i, v in zip(rob_reason_ids or [], rob_reason_vals or [])
                if (v or "").strip()
            }
            draft.accepted_edit_keys = [
                i["key"] for i, v in zip(accept_ids or [], accept_vals or [])
                if v and "y" in v
            ]
            draft.edit_reasons = {
                i["key"]: (v or "")
                for i, v in zip(edit_reason_ids or [], edit_reason_vals or [])
                if (v or "").strip()
            }
            try:
                save_draft(recommendations_dir, draft)
            except OSError as e:
                return f"Draft not saved: {e}"
            return ""

        # ---- Stage 3 aggregation: autosave the dated-note box --------------
        # Deliberately its OWN callback, keyed only on the textarea's blur: the
        # decision autosave above re-fires whenever the panel's rows are
        # rebuilt (a source switch does that), and if the note rode along it
        # could write the outgoing source's prose under the incoming source's
        # name. Blur is a real user action on the box, so there is no such
        # window here.
        @app.callback(
            Output("agg-draft-status", "children", allow_duplicate=True),
            Input("stage3-note-input", "n_blur"),
            State("stage3-note-input", "value"),
            State("source-picker", "value"),
            prevent_initial_call=True,
        )
        def _autosave_stage3_note(_n_blur, text, source_folder):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return no_update
            admin = current_reviewer(reviewer)
            draft = load_draft(recommendations_dir, src.source, admin)
            draft.source, draft.admin = src.source, admin
            draft.note_text = text or ""
            try:
                save_draft(recommendations_dir, draft)
            except OSError as e:
                return f"Draft not saved: {e}"
            return ""

        # ---- Stage 3 apply: confirm modal open / cancel -------------------
        _AGG_MODAL_OVERLAY = {
            "display": "block", "position": "fixed",
            "top": 0, "left": 0, "right": 0, "bottom": 0,
            "background": "rgba(0,0,0,0.4)", "zIndex": 1000, "overflow": "auto",
        }

        @app.callback(
            Output("agg-apply-modal", "style"),
            Output("agg-apply-modal-text", "children"),
            Input("agg-apply-btn", "n_clicks"),
            State("agg-summary", "children"),
            State("source-picker", "value"),
            prevent_initial_call=True,
        )
        def _open_apply_modal(_n, summary, source_folder):
            src = _source_from_folder(source_folder) if source_folder else None
            name = src.source if src else "(no source selected)"
            return _AGG_MODAL_OVERLAY, f"{name} — {summary or 'no decisions yet'}"

        @app.callback(
            Output("agg-apply-modal", "style", allow_duplicate=True),
            Input("agg-apply-cancel", "n_clicks"),
            Input("agg-apply-close", "n_clicks"),
            prevent_initial_call=True,
        )
        def _close_apply_modal(*_):
            return {"display": "none"}

        # ---- Stage 3 apply: generate the cut-n-paste command --------------
        # Like the Stage-2 baseline apply, we do NOT run mojave-apply as an
        # in-app subprocess (that inherited the app's env — the MOJAVE_CODE
        # pitfall). Instead compose the aggregated rec + a Stage-3 sidecar, then
        # show a copy-paste command the admin runs in a terminal (correct env,
        # plus mojave-apply's own confirm prompt). The command's --stage3-meta
        # makes mojave-apply do EVERYTHING atomically: apply + archive
        # considered + ledger (run N) + Status. The app writes only the staged
        # rec + sidecar under recommendations/ (never under Results/). The
        # command modal + Copy button are the shared Stage-2 ones.
        @app.callback(
            Output("agg-apply-modal", "style", allow_duplicate=True),
            Output("apply-cmd-modal", "style", allow_duplicate=True),
            Output("apply-cmd-text", "value", allow_duplicate=True),
            Output("apply-cmd-hint", "children", allow_duplicate=True),
            Output("agg-apply-status", "children"),
            Output("reload-counter", "data", allow_duplicate=True),
            Input("agg-apply-confirm", "n_clicks"),
            State({"type": "agg-rob-final", "cid": ALL}, "value"),
            State({"type": "agg-rob-final", "cid": ALL}, "id"),
            State({"type": "agg-rob-reason", "cid": ALL}, "value"),
            State({"type": "agg-rob-reason", "cid": ALL}, "id"),
            State({"type": "agg-edit-accept", "key": ALL}, "value"),
            State({"type": "agg-edit-accept", "key": ALL}, "id"),
            State({"type": "agg-edit-reason", "key": ALL}, "value"),
            State({"type": "agg-edit-reason", "key": ALL}, "id"),
            State("source-picker", "value"),
            State("reload-counter", "data"),
            State("numbering-checkbox", "value"),
            State("model-picker", "value"),
            prevent_initial_call=True,
        )
        def _apply_aggregated(_n, final_vals, final_ids, rob_reason_vals,
                              rob_reason_ids, accept_vals, accept_ids,
                              edit_reason_vals, edit_reason_ids,
                              source_folder, reload_ctr, numbering_val,
                              model_key):
            hide = {"display": "none"}

            def fail(msg):
                return (hide, no_update, no_update, no_update, msg, no_update)

            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return fail("No source selected.")
            if feature_ids_active(numbering_val, source_folder, model_key):
                return fail("Showing feature IDs — switch to cluster IDs "
                            "to apply Stage-3 decisions.")
            finals, rob_reasons, accepted, edit_reasons = _collect_decisions(
                final_ids, final_vals, rob_reason_ids, rob_reason_vals,
                accept_ids, accept_vals, edit_reason_ids, edit_reason_vals)
            recs = _submitted_recs(recommendations_dir, src.source)
            if not recs:
                return fail("No submissions to apply.")
            try:
                current_df = load_bundle(source_folder, "current").cluster_df
            except Exception as e:
                return fail(f"Could not load current model: {e}")
            view = build_aggregation_view(src.source, recs, current_df)
            rec = compose_aggregated(
                src.source, "aggregated",
                robustness_finals=finals, robustness_reasons=rob_reasons,
                accepted_edit_keys=accepted, edit_reasons=edit_reasons,
                store_payload=view.store_payload())

            today = _date.today().isoformat()
            md = read_note(notes_dir, src.source)
            ledger_text = get_section(md, "ledger") if md else ""
            run_index = ledger_text.count("Stage 3 reconciliation") + 1

            # ---- Empty-rec finalize: do the Stage-3 bookkeeping in-app ----
            # No aggregated decisions to apply means there is no Results/
            # mutation, hence no mojave-apply to run. Still do the
            # bookkeeping the user expects from a Stage 3 conclusion:
            # archive considered submissions, append a "no changes" ledger
            # entry that folds in pending reviewer comments, set Status.
            # Writes nothing under Results/. Bumps reload-counter so
            # badges / picker labels / panel refresh.
            if rec.is_empty():
                try:
                    if md is None:
                        md = scaffold(src.source, src.epoch_min, src.epoch_max)
                    comments = unrecorded_notes_seed(
                        recommendations_dir, src.source, md)
                    entry = stage3_no_change_ledger_entry(
                        view, finalized_by=current_reviewer(reviewer),
                        date=today, run_index=run_index, comments=comments)
                    md = append_ledger(md, entry)
                    md = set_status(
                        md, f"Stage 3 done · finalized (no changes) {today}")
                    write_note(notes_dir, src.source, md)
                    slugs = [reviewer_slug(r.reviewer) for r in recs]
                    archive_considered_submissions(
                        recommendations_dir, src.source, slugs, date=today)
                    # Round concluded: the in-progress drafts have served their
                    # purpose, and leaving them would pre-fill the NEXT round's
                    # panel with this one's picks. The reload-counter bump
                    # below re-renders the panel without them.
                    delete_drafts(recommendations_dir, src.source)
                except Exception as e:
                    return fail(f"Finalize failed: {e}")
                return (hide, no_update, no_update, no_update,
                        f"Finalized (run {run_index}) — no changes applied "
                        f"({len(recs)} submission(s) archived).",
                        int(reload_ctr or 0) + 1)

            # ---- Decisions to apply: generate the cut-n-paste command -----
            stage3_dir = recommendations_dir / src.source / "stage3"
            stage3_dir.mkdir(parents=True, exist_ok=True)
            # mojave-apply archives this to applied/<date>__aggregated.json.
            staging = stage3_dir / "aggregated.json"
            staging.write_text(json.dumps(rec.to_dict(), indent=2))

            # Pre-render the Stage-3 bookkeeping into the sidecar that the
            # command's --stage3-meta consumes. ``{{BACKUP_REF}}`` is a
            # placeholder mojave-apply fills with the backup it actually cuts;
            # the run number is counted from the ledger now.
            #
            # The round's reviewer comments go INTO the entry: applying archives
            # the submissions to considered/, so this is the last point they are
            # reachable. Omitting them here is exactly the bug that lost
            # comments on every apply-with-decisions before 2026-08-05.
            entry = stage3_ledger_entry(
                view, finals=finals, rob_reasons=rob_reasons,
                accepted_keys=accepted, edit_reasons=edit_reasons,
                applied_by=current_reviewer(reviewer), date=today,
                backup_ref="{{BACKUP_REF}}", run_index=run_index,
                comments=unrecorded_notes_seed(
                    recommendations_dir, src.source, md))
            sidecar = stage3_dir / "aggregated.stage3.json"
            sidecar.write_text(json.dumps({
                "considered_slugs": [reviewer_slug(r.reviewer) for r in recs],
                "ledger_entry": entry,
                "status": f"Stage 3 done · applied {today}",
                "date": today,
            }, indent=2))

            prod_dir = os.environ.get("MOJAVE_CODE") or str(Path(results_dir).parent)
            cmd = " \\\n    ".join([
                "mojave-apply",
                f"--results-dir {shlex.quote(str(results_dir))}",
                f"--source {shlex.quote(Path(source_folder).name)}",
                f"--recommendation {shlex.quote(str(staging))}",
                f"--recommendations-dir {shlex.quote(str(recommendations_dir))}",
                f"--production-code-dir {shlex.quote(prod_dir)}",
                f"--stage3-meta {shlex.quote(str(sidecar))}",
            ])
            overlay = {"display": "block", "position": "fixed", "top": "0",
                       "left": "0", "right": "0", "bottom": "0",
                       "background": "rgba(0,0,0,0.4)", "zIndex": 1000,
                       "overflow": "auto"}
            hint = (f"Run in a terminal with write access to Results/ "
                    f"(MOJAVE_CODE / MOJAVE_DATA set). One step: applies the "
                    f"aggregated decisions, archives {len(recs)} considered "
                    f"submission(s), writes the run-{run_index} ledger entry, and "
                    f"sets Status. Then click ↻ Reload here.")
            return (hide, overlay, cmd, hint,
                    f"Command generated (run {run_index}) — copy it below, then Reload.",
                    no_update)

        # ---- Stage 3: flag the source as "needs discussion" (in-app) -------
        # Leaves the source in Stage 2 (phase ``open`` — submissions stay open,
        # nothing is archived, Results/ is untouched). The notes Status gets a
        # ``needs discussion`` suffix so every reviewer sees a global tag in the
        # source picker (see layout._reviewer_status). A dated ledger entry
        # records the action and folds in any pending reviewer comments so they
        # land in notes.md regardless of how the discussion shakes out. Bumps
        # reload-counter so the picker labels refresh.
        @app.callback(
            Output("agg-apply-status", "children", allow_duplicate=True),
            Output("reload-counter", "data", allow_duplicate=True),
            Input("agg-needs-discussion-btn", "n_clicks"),
            State("source-picker", "value"),
            State("reload-counter", "data"),
            prevent_initial_call=True,
        )
        def _mark_needs_discussion(_n, source_folder, reload_ctr):
            src = _source_from_folder(source_folder) if source_folder else None
            if src is None:
                return "No source selected.", no_update
            if source_phase(recommendations_dir, src.source) != "open":
                return ("Needs Discussion only applies to sources in Stage 2 "
                        "(open phase).", no_update)
            today = _date.today().isoformat()
            try:
                md = read_note(notes_dir, src.source)
                if md is None:
                    md = scaffold(src.source, src.epoch_min, src.epoch_max)
                # Preserve any pending reviewer comments into the ledger so
                # they live in notes.md even if the submissions are later
                # archived (Stage 3 apply / a future finalize path). Same
                # rendering as the two Stage-3 apply paths, so a comment that
                # lands here is recognized as recorded by all of them (and by
                # mojave-review-audit-notes).
                comments = unrecorded_notes_seed(
                    recommendations_dir, src.source, md)
                by = current_reviewer(reviewer)
                heading = (f"### {today} — Flagged: needs discussion "
                           f"(by {by})")
                md = append_ledger(md, "\n".join(
                    [heading] + reviewer_comments_block(comments)))
                # Strip any prior ``· needs discussion …`` segment so repeated
                # clicks just refresh the date rather than appending.
                current = get_status(md) or "Stage 2 done"
                base = re.sub(r"\s*·\s*needs discussion[^·]*\s*", " ",
                              current, flags=re.IGNORECASE)
                base = re.sub(r"\s+·\s+", " · ", base).strip()
                md = set_status(md, f"{base} · needs discussion {today}")
                write_note(notes_dir, src.source, md)
            except Exception as e:
                return f"Flag failed: {e}", no_update
            return (f"Flagged as needs discussion ({today}).",
                    int(reload_ctr or 0) + 1)

        # The apply / discussion-flag status message is about the source it ran
        # on; clear it when the admin switches sources so a stale "Flagged…" or
        # "Command generated…" note doesn't bleed onto the next source. Keyed
        # on the picker only — NOT reload-counter, which _mark_needs_discussion
        # bumps in the same turn it sets the message.
        @app.callback(
            Output("agg-apply-status", "children", allow_duplicate=True),
            Input("source-picker", "value"),
            prevent_initial_call=True,
        )
        def _clear_agg_status(_source_folder):
            return ""

    # ---- robust-flag warning banner --------------------------------------
    # Read-only: flag a source whose saved CSV has a bad robust flag — either
    # inconsistent across a cluster's epochs, or robust on a cluster too thin
    # to be eligible (< 5 use_in_fit epochs, so the Robustness tab can't even
    # list it). Both are latent data bugs; the plots still render via the
    # per-cluster robust rule. This just surfaces the source for repair via the
    # audit CLI. The bundle is cached (loaded by the plot callbacks too), so
    # this is a cheap groupby — no meaningful load-time cost.
    @app.callback(
        Output("robust-warning", "children"),
        Output("robust-warning", "style"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("reload-counter", "data"),
    )
    def _robust_warning(source_folder, model_key, _reload_counter):
        hidden = {"display": "none"}
        if not source_folder or not model_key:
            return "", hidden
        try:
            bundle = load_bundle(source_folder, _effective_model_for_load(model_key))
        except Exception:
            return "", hidden
        bad = robust_inconsistencies(bundle.cluster_df)
        thin = robust_ineligible(bundle.cluster_df)
        if not bad and not thin:
            return "", hidden
        bits = []
        if bad:
            cids = ", ".join(str(c) for c in sorted(bad))
            bits.append(f"the saved robust flag is inconsistent across epochs "
                        f"for cluster(s) {cids} (the plots show one value per "
                        f"cluster)")
        if thin:
            thin_str = ", ".join(f"{c} ({n} use_in_fit epoch{'' if n == 1 else 's'})"
                                 for c, n in sorted(thin.items()))
            bits.append(f"cluster(s) {thin_str} are marked robust but need at "
                        f"least {ELIGIBILITY_MIN_FIT} to be eligible")
        msg = (f"⚠ {'; '.join(bits)}. The on-disk model has a data problem an "
               f"admin can repair with: mojave-review-audit-robust --apply")
        style = {"display": "block", "background": "#fff3cd", "color": "#664d03",
                 "border": "1px solid #ffe69c", "borderRadius": "4px",
                 "padding": "0.4em 0.7em", "margin": "0.25em 0", "fontSize": "0.82em"}
        return msg, style

    # ---- model picker (depends on source) --------------------------------
    # Options include:
    #   - "current"                        — the live model
    #   - "backup_NNN"                     — saved backup runs
    #   - "rec:<slug>"                     — other reviewers' submitted recommendations
    #                                         applied on top of "current"
    # ``reload-counter`` is an Input so a Reload click also re-scans the
    # backups/ directory (in case a new backup landed on disk) and the
    # recommendations dir (in case a new reviewer's JSON appeared).
    @app.callback(
        Output("model-picker", "options"),
        Output("model-picker", "value"),
        Input("source-picker", "value"),
        Input("reload-counter", "data"),
    )
    def _populate_models(source_folder: str | None, _reload_counter):
        if not source_folder:
            return [], None
        src = _source_from_folder(source_folder)
        if src is None:
            return [], None
        models = list_models(src)
        opts = [{"label": mf.label, "value": mf.key} for mf in models]
        # Other reviewers' submitted rec files at
        # <recs>/<source>/submitted/<slug>.json, excluding the current user's
        # own slug (their own draft is visible via Visualize). The current
        # user's name is
        # resolved per-request — in token-auth mode that means each user
        # sees the dropdown filtered against *their* slug, not whichever
        # one happened to be captured at app start.
        own_slug = reviewer_slug(current_reviewer(reviewer))
        for slug in list_other_reviewer_slugs(recommendations_dir, src.source, own_slug):
            opts.append({"label": f"Rec: {slug}", "value": f"rec:{slug}"})
        return opts, (opts[0]["value"] if opts else None)

    # ---- summary figure --------------------------------------------------
    def _build_summary_fig(source_folder, model_key, view, vector_scale,
                           selection, visualize_val, cluster_rows, edits,
                           no_changes_val, hide_non_robust_val, only_3sigma_val,
                           agg_rec, uirev_prefix, reset_counter=0,
                           astrometry_val=None, numbering_val=None):
        """Resolve the plot dataframe and build a summary figure.

        Shared by the left (header ``view-picker``) summary and the right-pane
        second summary so their rec-application, position error bars and
        gold-diamond selection highlight can never drift apart. ``uirev_prefix``
        keeps the two graphs' zoom state independent; ``reset_counter`` folds
        into the key so the "Reset view" button forces a full axis re-init
        (the summary's equivalent of the overlay's Reset view — a one-click
        flush for any stale axis/domain state, e.g. a letterbox that got stuck).
        """
        if not source_folder or not model_key:
            return go.Figure()
        src = _source_from_folder(source_folder)
        if src is None:
            return go.Figure()
        df = _resolve_df_for_plot(
            source_folder, src.source, model_key,
            visualize_val=visualize_val, cluster_rows=cluster_rows,
            edits=edits, no_changes_val=no_changes_val, agg_rec=agg_rec,
            astrometry_val=astrometry_val,
        )
        # 1-sigma centroid-position uncertainties from the clean components,
        # for error bars on the Position view (distance + XY panels) and the
        # Position Angle view (PA error bars). Other views don't use them, so
        # skip the work. Computed on the plotted (rec-applied) df so CC→cluster
        # membership matches what's shown. Decoration only — never break the plot.
        if view in ("Position", "Position Angle"):
            try:
                eff_bundle = load_bundle(
                    source_folder, _effective_model_for_load(model_key))
                if eff_bundle.plotdata is not None:
                    from ..plots.uncertainty import attach_position_uncertainties
                    df = attach_position_uncertainties(
                        df, eff_bundle.plotdata.cc_data,
                        eff_bundle.plotdata.cc_labels)
            except Exception:
                pass
        # Apply the user's current selection to the dataframe so the existing
        # gold open-diamond overlay highlights the chosen points across views.
        df["select"] = False
        if selection:
            sel_keys = {(int(s["cid"]), round(float(s["epoch"]), 4))
                        for s in selection
                        if s.get("cid") is not None and s.get("epoch") is not None}
            if sel_keys:
                cids = df["clusterID"].astype(int).to_numpy()
                eps = df["epoch"].round(4).to_numpy()
                mask = [(int(c), float(e)) in sel_keys for c, e in zip(cids, eps)]
                df.loc[mask, "select"] = True
        # z drives the (1+z) host-frame Tb correction and beta_app on the
        # Kinematics hovers; 0.0 (unknown) leaves Tb as the observed value.
        z = redshift_for(_redshift_map, src.source) or 0.0
        # The per-panel badge names the frame when it isn't the plain core, so
        # a screenshot is never ambiguous about what (0, 0) means.
        label = src.source
        origin_label = "core"
        if astrometry_val and astrometry_for(_astrometry, src.source):
            label = f"{src.source}  ·  astrometric ref"
            # (0,0) is no longer the core — the core cluster plots just off it.
            origin_label = "reference"
        # Feature IDs vs cluster IDs. Derived from the PLOTTED df, so a model
        # without the column (a backup) silently stays on clusterID, and a
        # visualized merge that folds two features into one cluster labels it
        # with both ("4+5") instead of picking one.
        labels = cluster_labels_for(df, _use_feature_ids(numbering_val))
        if labels.is_feature:
            label = f"{label}  ·  feature IDs"
        fig = build_summary_figure(
            df, view=view, z=z,
            vector_scale_factor=vector_scale or 1.0,
            hide_non_robust=bool(hide_non_robust_val),
            only_3sigma=bool(only_3sigma_val),
            source_label=label,
            origin_label=origin_label,
            labels=labels,
        )
        # Persist the user's zoom across selection clicks, visualize toggle,
        # vector scale change, edits etc. — anything that doesn't change the
        # axes themselves. The key changes on (source, view) because those
        # genuinely swap the underlying data domain or the axis identities
        # (Position vs Kinematics, etc.), and reusing the old zoom there would
        # just be confusing. The prefix keeps the left and right summary graphs
        # from sharing (and clobbering) each other's zoom.
        #
        # ``model_key`` is deliberately NOT in the key (reviewer request
        # 2026-11-02): switching current ⇄ backup_NNN ⇄ alt_model_NNN ⇄
        # Rec:<slug> is how you COMPARE models, and that comparison is only
        # meaningful at a fixed zoom — every model here is the same source over
        # the same epochs, so the axes mean the same thing. The trade-off is
        # that Plotly keys its retained UI edits (legend hide/isolate included)
        # by trace INDEX, so a model whose cluster set differs can land a
        # hidden-trace flag on a different cluster; "↺ Reset view" is the
        # one-click flush. The app already behaves this way for every other
        # data-changing input (visualize, hide-non-robust, pending edits),
        # which leave uirevision untouched.
        fig.update_layout(
            uirevision=(f"{uirev_prefix}:{source_folder}:{view}"
                        f":{reset_counter or 0}"))
        return fig

    @app.callback(
        Output("summary-graph", "figure"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("view-picker", "value"),
        Input("vector-scale", "value"),
        Input("selection-store", "data"),
        Input("visualize-checkbox", "value"),
        Input("cluster-feedback-table", "data"),
        Input("edits-store", "data"),
        Input("no-changes-checkbox", "value"),
        Input("hide-non-robust-checkbox", "value"),
        Input("only-3sigma-checkbox", "value"),
        Input("reload-counter", "data"),
        Input("agg-preview-rec", "data"),
        Input("summary-reset-counter", "data"),
        Input("astrometry-checkbox", "value"),
        Input("numbering-checkbox", "value"),
    )
    def _refresh_summary(source_folder, model_key, view, vector_scale,
                         selection, visualize_val, cluster_rows, edits,
                         no_changes_val, hide_non_robust_val, only_3sigma_val,
                         _reload_counter, agg_rec, summary_reset, astrometry_val,
                         numbering_val):
        return _build_summary_fig(
            source_folder, model_key, view, vector_scale, selection,
            visualize_val, cluster_rows, edits, no_changes_val,
            hide_non_robust_val, only_3sigma_val, agg_rec, "summary",
            reset_counter=summary_reset, astrometry_val=astrometry_val,
            numbering_val=numbering_val)

    # ---- second summary (right pane) -------------------------------------
    # Renders a second summary view in place of the epoch overlay when the
    # right-pane-mode selector is set to a view (not "overlay"). Same inputs as
    # the left summary EXCEPT the view comes from right-pane-mode; the right
    # pane does not originate selections (read-only), but the gold-diamond
    # highlight still shows because ``select`` rides along in the resolved df.
    @app.callback(
        Output("summary-graph-right", "figure"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("right-pane-mode", "value"),
        Input("vector-scale", "value"),
        Input("selection-store", "data"),
        Input("visualize-checkbox", "value"),
        Input("cluster-feedback-table", "data"),
        Input("edits-store", "data"),
        Input("no-changes-checkbox", "value"),
        Input("hide-non-robust-checkbox", "value"),
        Input("only-3sigma-checkbox", "value"),
        Input("reload-counter", "data"),
        Input("agg-preview-rec", "data"),
        Input("summary-reset-counter", "data"),
        Input("astrometry-checkbox", "value"),
        Input("numbering-checkbox", "value"),
    )
    def _refresh_summary_right(source_folder, model_key, mode, vector_scale,
                               selection, visualize_val, cluster_rows, edits,
                               no_changes_val, hide_non_robust_val,
                               only_3sigma_val, _reload_counter, agg_rec,
                               summary_reset, astrometry_val, numbering_val):
        # "overlay" → the epoch overlay is showing; the right summary is hidden,
        # so do no work.
        if mode == "overlay":
            return go.Figure()
        return _build_summary_fig(
            source_folder, model_key, mode, vector_scale, selection,
            visualize_val, cluster_rows, edits, no_changes_val,
            hide_non_robust_val, only_3sigma_val, agg_rec, "summary-right",
            reset_counter=summary_reset, astrometry_val=astrometry_val,
            numbering_val=numbering_val)

    # ---- summary Reset view button ---------------------------------------
    # Bumps a counter folded into BOTH summary graphs' uirevision, forcing a
    # full axis re-init on click — the summary's equivalent of the overlay's
    # Reset view. One-click flush for stale axis / domain state (e.g. an
    # equal-aspect letterbox that got stuck), covering either pane.
    @app.callback(
        Output("summary-reset-counter", "data"),
        Input("summary-reset", "n_clicks"),
        State("summary-reset-counter", "data"),
        prevent_initial_call=True,
    )
    def _bump_summary_reset(_n, current):
        return int(current or 0) + 1

    # ---- right-pane mode toggle (overlay ⇄ second summary) ----------------
    @app.callback(
        Output("overlay-mode-container", "style"),
        Output("summary-right-container", "style"),
        Input("right-pane-mode", "value"),
    )
    def _toggle_right_pane(mode):
        # Hiding overlay-mode-container also hides the epoch controls (◀/▶,
        # slider, label, montage) it wraps — satisfies "hide epoch controls in
        # alt modes". The epoch buttons stay in the DOM so ←/→ resolve
        # harmlessly; keyboard.js is untouched.
        if mode == "overlay":
            return {}, {"display": "none"}
        return {"display": "none"}, {}

    # ---- selection store: click toggles -----------------------------------
    # Click-only on purpose. Box-select / lasso-select have been stripped
    # from the summary plot's modebar (see ui/layout.py) because their
    # all-or-nothing semantics surprised reviewers — there's no way to
    # partially undo a sweep, and an accidental select-mode drag could
    # strand them with a selection they couldn't reverse without first
    # finding the modebar's reset.
    #
    # The summary graph carries customdata=[cid, epoch] on every cluster
    # point, so identifying clicked points is just reading that field.
    # The callback fires only on Position / Flux / Polarization views;
    # Kinematics has its own interpretation of clicks.
    #
    # We must reset clickData to None after each handled click — Dash only
    # fires the callback when the Input *value* changes, and re-clicking
    # the same point would otherwise yield an identical clickData dict and
    # the toggle would silently fail to deselect on the second click.
    @app.callback(
        Output("selection-store", "data", allow_duplicate=True),
        Output("summary-graph", "clickData", allow_duplicate=True),
        Input("summary-graph", "clickData"),
        State("selection-store", "data"),
        State("view-picker", "value"),
        prevent_initial_call=True,
    )
    def _toggle_on_click(click_data, current, view):
        if view == "Kinematics" or not click_data:
            return no_update, no_update
        pts = click_data.get("points") or []
        out = list(current or [])
        existing = {(int(s["cid"]), round(float(s["epoch"]), 4))
                    for s in out
                    if s.get("cid") is not None and s.get("epoch") is not None}
        changed = False
        for p in pts:
            cd = p.get("customdata")
            if not cd or len(cd) < 2:
                continue
            try:
                cid = int(cd[0])
                epoch = round(float(cd[1]), 4)
            except (TypeError, ValueError):
                continue
            key = (cid, epoch)
            if key in existing:
                out = [s for s in out
                       if not (int(s["cid"]) == cid
                               and round(float(s["epoch"]), 4) == epoch)]
                existing.discard(key)
            else:
                out.append({"cid": cid, "epoch": epoch})
                existing.add(key)
            changed = True
        # Reset clickData so a repeat click on the same point fires again.
        return (out if changed else no_update), None

    # (Previously had a sibling _replace_on_box callback on
    # summary-graph.selectedData for the box-select / lasso flows. Since
    # those modebar buttons are now stripped in ui/layout.py, selectedData
    # can no longer fire and the callback was dead code.)

    # ---- visualize-checkbox state managed by the source + model ----------
    # Locked source   -> disabled, OFF  (wins over every model branch below)
    # model=current   -> user-controllable, default on
    # model=backup_*  -> disabled, off  (no recs apply to a backup)
    # model=rec:<>    -> disabled, on   (visualization is the whole point)
    #
    # The source branch comes first because a reviewer who cannot *record* a
    # recommendation should not be able to apply one either: on a locked
    # source the only thing left to visualize is their own stale `current/`
    # draft — unfinishable, unsubmittable, and indistinguishable on screen
    # from the real model. `--admin` is not locked, so the Stage-3 preview
    # path is untouched. Reviewer decision 2026-12-08.
    def _visualize_opt(disabled: bool, label: str | None = None):
        return [{"label": label or " Visualize recommendations",
                 "value": "yes", "disabled": disabled}]

    @app.callback(
        Output("visualize-checkbox", "options"),
        Output("visualize-checkbox", "value", allow_duplicate=True),
        Input("model-picker", "value"),
        Input("source-picker", "value"),
        prevent_initial_call=True,
    )
    def _manage_visualize_checkbox(model_key, source_folder):
        src = _source_from_folder(source_folder) if source_folder else None
        if src is not None and recommendations_locked(
            recommendations_dir, src.source, admin=admin):
            # Say why, like the panel's lock note — a control that silently
            # greys out reads as a bug.
            return _visualize_opt(
                True, " Visualize recommendations (source closed)"), []
        if not model_key:
            return _visualize_opt(True), []
        if model_key == "current":
            return _visualize_opt(False), no_update
        if model_key.startswith("rec:"):
            return _visualize_opt(True), ["yes"]
        # backup_NNN or unknown
        return _visualize_opt(True), []

    # ---- clear selection when source or model changes --------------------
    @app.callback(
        Output("selection-store", "data", allow_duplicate=True),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        prevent_initial_call=True,
    )
    def _clear_selection_on_swap(*_):
        return []

    # ---- vector-scale visibility -----------------------------------------
    @app.callback(
        Output("vector-scale-row", "style"),
        Input("view-picker", "value"),
        Input("right-pane-mode", "value"),
    )
    def _toggle_scale_row(view, right_mode):
        base = {"alignItems": "center", "padding": "0.25em 1em", "fontSize": "0.9em"}
        # Show the slider when either pane is on Kinematics (it drives both).
        show = view == "Kinematics" or right_mode == "Kinematics"
        return {**base, "display": "flex" if show else "none"}

    # ---- epoch slider population (depends on source + model) -------------
    @app.callback(
        Output("epoch-slider", "min"),
        Output("epoch-slider", "max"),
        Output("epoch-slider", "marks"),
        Output("epoch-slider", "value"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("reload-counter", "data"),
        State("epoch-slider", "value"),
    )
    def _populate_epoch_slider(source_folder, model_key, _reload_counter, current_val):
        if not source_folder or not model_key:
            return 0, 0, {}, 0
        # rec:<slug> has no bundle of its own — its epochs are current's.
        bundle = load_bundle(source_folder, _effective_model_for_load(model_key))
        if bundle.plotdata is None:
            return 0, 0, {}, 0
        n = len(bundle.plotdata.epoch_info)
        if n == 0:
            return 0, 0, {}, 0
        # one mark every ~6 epochs, labeled with the integer year
        step = max(1, n // 6)
        marks = {
            int(i): f"{bundle.plotdata.epoch_info[i]['epoch_val']:.0f}"
            for i in range(0, n, step)
        }
        marks[n - 1] = f"{bundle.plotdata.epoch_info[n - 1]['epoch_val']:.0f}"
        # preserve current value if still valid; otherwise reset to 0
        new_val = current_val if current_val is not None and 0 <= current_val < n else 0
        return 0, n - 1, marks, new_val

    # ---- ◀ / ▶ buttons step the slider -----------------------------------
    @app.callback(
        Output("epoch-slider", "value", allow_duplicate=True),
        Input("epoch-prev", "n_clicks"),
        Input("epoch-next", "n_clicks"),
        State("epoch-slider", "value"),
        State("epoch-slider", "min"),
        State("epoch-slider", "max"),
        prevent_initial_call=True,
    )
    def _step_epoch(_prev_n, _next_n, value, lo, hi):
        if value is None or lo is None or hi is None:
            return no_update
        trig = ctx.triggered_id
        if trig == "epoch-prev":
            return max(int(lo), int(value) - 1)
        if trig == "epoch-next":
            return min(int(hi), int(value) + 1)
        return no_update

    # ---- epoch label readout ---------------------------------------------
    @app.callback(
        Output("epoch-label", "children"),
        Output("active-epoch", "data"),
        Output("montage-link", "href"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("epoch-slider", "value"),
        Input("reload-counter", "data"),
    )
    def _epoch_label(source_folder, model_key, epoch_int, _reload_counter):
        if not source_folder or not model_key or epoch_int is None:
            return "", None, "#"
        # rec:<slug> has no bundle of its own — its epochs are current's.
        bundle = load_bundle(source_folder, _effective_model_for_load(model_key))
        if bundle.plotdata is None or epoch_int >= len(bundle.plotdata.epoch_info):
            return "", None, "#"
        info = bundle.plotdata.epoch_info[int(epoch_int)]
        epoch_val = float(info['epoch_val'])
        epoch_name = str(info['epoch_name'])
        # Link the per-epoch MOJAVE montage.png (opened in a new tab).
        src = _source_from_folder(source_folder)
        montage_href = "#"
        if src is not None:
            source_no_band, band = split_source_band(src.source)
            montage_href = mojave_montage_url(source_no_band, band, epoch_name)
        # active-epoch (decimal year) drives the vertical epoch marker the
        # clientside callback draws on the epoch-axis summary plots.
        return f"{epoch_name}  ·  {epoch_val:.4f}", epoch_val, montage_href

    # ---- overlay figure --------------------------------------------------
    @app.callback(
        Output("overlay-graph", "figure"),
        Output("beam-params", "data"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("epoch-slider", "value"),
        Input("visualize-checkbox", "value"),
        Input("cluster-feedback-table", "data"),
        Input("edits-store", "data"),
        Input("no-changes-checkbox", "value"),
        Input("use-fits-checkbox", "value"),
        Input("stack-image-checkbox", "value"),
        Input("overlay-reset-counter", "data"),
        Input("reload-counter", "data"),
        Input("agg-preview-rec", "data"),
        Input("astrometry-checkbox", "value"),
        Input("numbering-checkbox", "value"),
    )
    def _refresh_overlay(source_folder, model_key, epoch_int,
                         visualize_val, cluster_rows, edits, no_changes_val,
                         use_fits_val, stacked_val, reset_counter,
                         _reload_counter, agg_rec, astrometry_val,
                         numbering_val):
        if not source_folder or not model_key or epoch_int is None:
            return go.Figure(), None
        src = _source_from_folder(source_folder)
        if src is None:
            return go.Figure(), None
        # The overlay needs the npz (cc_data / cc_labels / epoch_info), which
        # only the "current" bundle has. For rec:<slug>, fall back to current.
        eff_key = _effective_model_for_load(model_key)
        bundle = load_bundle(source_folder, eff_key)
        source_no_band, band = split_source_band(src.source)
        # If recommendations are being visualised, swap in the modified
        # cluster_df before rendering. The npz fields stay untouched.
        applied_df = _resolve_df_for_plot(
            source_folder, src.source, model_key,
            visualize_val=visualize_val, cluster_rows=cluster_rows,
            edits=edits, no_changes_val=no_changes_val, agg_rec=agg_rec,
            astrometry_val=astrometry_val,
        )
        # Astrometric coverage is per-epoch, so the badge has to say which
        # frame THIS epoch is in — a reviewer scrubbing a partially covered
        # source crosses the boundary without any other visible cue.
        ref_label = ""
        origin_label = "core"
        sa = astrometry_for(_astrometry, src.source) if astrometry_val else None
        in_range = (bundle.plotdata is not None
                    and 0 <= int(epoch_int) < len(bundle.plotdata.epoch_info))
        if sa is not None and in_range:
            ep_name = str(bundle.plotdata.epoch_info[int(epoch_int)]["epoch_name"])
            ae = sa.epochs.get(ep_name)
            if ae is not None:
                ref_label = (
                    f"Origin: astrometric (mean of {sa.n_epochs} epochs) · "
                    f"core offset {ae.dx:+.3f}, {ae.dy:+.3f} mas")
                # On a covered epoch the × is the fixed sky position, not the
                # core; on an uncovered one it IS the core, so leave it.
                origin_label = "reference"
            else:
                ref_label = "Origin: fitted core (no astrometry this epoch)"
        # Numbering for the drawn cluster labels. From the APPLIED df, so it
        # matches the summary pane beside it (same resolution path).
        _labels = cluster_labels_for(applied_df, _use_feature_ids(numbering_val))
        if not applied_df.equals(bundle.cluster_df):
            # Construct a shallow shim bundle with the patched df. The
            # SourceBundle dataclass is mutable; cheap to copy fields.
            from dataclasses import replace as _replace
            bundle = _replace(bundle, cluster_df=applied_df)
        # Scope uirevision to the SOURCE so the user's zoom persists while
        # they're scrubbing epochs AND while they're switching models (same
        # source, same epochs, same axes — switching models is how you compare
        # them, and that needs a fixed view; reviewer request 2026-11-02). A
        # source change still starts from a clean axis state, which is also our
        # defence against the rare "missing overlay on some epochs" symptom: a
        # fully constant uirevision would let Plotly carry stale axis or
        # trace-visibility state across hours of figure updates. "↺ Reset view"
        # bumps the counter in the key as the explicit flush.
        return overlay_figure_for_epoch(
            bundle, int(epoch_int), cache_dir,
            source_no_band=source_no_band, band=band,
            fits_data_dir=fits_data_dir,
            image_source="fits" if use_fits_val else "synthesize",
            stacked=bool(stacked_val),
            uirevision=f"overlay:{source_folder}:{reset_counter or 0}",
            source_label=(f"{src.source}  ·  feature IDs"
                          if _labels.is_feature else src.source),
            ref_label=ref_label,
            origin_label=origin_label,
            labels=_labels,
        )

    # ---- numbering: per-source default + availability --------------------
    # Feature IDs are the default only once a source is `final` (its cluster
    # set is settled and those are the numbers that get published); while the
    # review is live the default stays clusterID, the numbering every
    # recommendation is written in. The option is disabled outright on a model
    # whose CSV has no featureID column — every backup, and any pre-2026-12
    # run — so a reviewer never ticks it and sees nothing change.
    #
    # Switching MODEL deliberately preserves the reviewer's current pick
    # (comparing models is the reason to switch, and bouncing the numbering
    # back each time would fight that); switching SOURCE re-applies the
    # per-source default.
    @app.callback(
        Output("numbering-checkbox", "value"),
        Output("numbering-checkbox", "options"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("reload-counter", "data"),
        State("numbering-checkbox", "value"),
    )
    def _init_numbering(source_folder, model_key, _reload_counter, current_val):
        available = model_has_feature_ids(source_folder, model_key)
        label = (" Show cluster IDs (enables recommendations)" if available
                 else " Show cluster IDs (no feature IDs in this model)")
        opts = [{"label": label, "value": CLUSTER_MODE,
                 "disabled": not available}]
        if not available:
            return [CLUSTER_MODE], opts
        if ctx.triggered_id == "model-picker" and current_val is not None:
            return current_val, opts
        src = _source_from_folder(source_folder) if source_folder else None
        phase = source_phase(recommendations_dir, src.source) if src else "open"
        return ([] if feature_ids_default_on(phase) else [CLUSTER_MODE]), opts

    # Separate from _init_numbering because it has to react to the reviewer
    # ticking the box, and a component property cannot be both an Input and an
    # Output of one callback.
    @app.callback(
        Output("numbering-status", "children"),
        Input("numbering-checkbox", "value"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("reload-counter", "data"),
    )
    def _numbering_status(numbering_val, source_folder, model_key,
                          _reload_counter):
        if not model_has_feature_ids(source_folder, model_key):
            return "— no feature IDs in this model"
        if wants_cluster_ids(numbering_val):
            return "— feature IDs available"
        return "— showing feature IDs (read-only)"

    # ---- astrometric-reference availability + status ---------------------
    # Coverage is partial in two directions: only ~55% of the sample has any
    # astrometric position at all, and a covered source usually has them for a
    # minority of its MOJAVE epochs. Report both next to the checkbox, and
    # disable the option outright where there is nothing to apply, so a
    # reviewer never wonders why ticking it changed nothing.
    @app.callback(
        Output("astrometry-checkbox", "options"),
        Output("astrometry-status", "children"),
        Input("source-picker", "value"),
        Input("model-picker", "value"),
        Input("reload-counter", "data"),
    )
    def _astrometry_status(source_folder, model_key, _reload_counter):
        opt = {"label": " Astrometric reference", "value": "yes"}
        if not _astrometry:
            return [{**opt, "disabled": True}], "(no astrometry file)"
        src = _source_from_folder(source_folder) if source_folder else None
        if src is None:
            return [opt], ""
        sa = astrometry_for(_astrometry, src.source)
        if sa is None:
            return [{**opt, "disabled": True}], "(none for this source)"
        # Count the epochs that actually join, not just the file's rows: a few
        # astrometric dates have no matching MOJAVE epoch in our CSVs.
        try:
            df = load_bundle(source_folder,
                             _effective_model_for_load(model_key)).cluster_df
            _df2, info = apply_astrometric_reference(df, sa)
            return [opt], f"({info.n_matched} / {info.n_epochs} epochs)"
        except Exception:
            return [opt], f"({sa.n_epochs} epochs)"

    # ---- overlay Reset view button ---------------------------------------
    # Increments a counter that participates in the overlay's uirevision
    # key, so the figure gets a brand-new key and Plotly does a full
    # redraw + axis reset. The escape hatch when Plotly's SVG layer ends
    # up stale after a long marathon of figure updates.
    @app.callback(
        Output("overlay-reset-counter", "data"),
        Input("overlay-reset", "n_clicks"),
        State("overlay-reset-counter", "data"),
        prevent_initial_call=True,
    )
    def _bump_reset_counter(_n, current):
        return int(current or 0) + 1

    # ---- clientside: reposition beam ellipse on zoom/pan -----------------
    # Runs in the browser. Uses Plotly.restyle directly on the graph div so
    # Dash never replaces the figure object — that's important because a
    # figure-output replacement here was clobbering uirevision-driven zoom
    # persistence on epoch change. Returning no_update keeps the dummy
    # output untouched.
    app.clientside_callback(
        """
        function(relayoutData, beamParams) {
            if (!beamParams || !relayoutData) {
                return window.dash_clientside.no_update;
            }
            var wrapper = document.getElementById('overlay-graph');
            if (!wrapper) return window.dash_clientside.no_update;
            var gd = wrapper.querySelector('.js-plotly-plot');
            if (!gd || !window.Plotly) return window.dash_clientside.no_update;

            var bmaj = beamParams.bmaj, bmin = beamParams.bmin, bpa = beamParams.bpa;
            var idx = beamParams.beam_idx;

            // Pick the current viewport. relayoutData may carry an explicit
            // range from a zoom/pan, or {xaxis.autorange: true} on reset.
            var xRange, yRange;
            if (relayoutData['xaxis.autorange'] !== undefined
                || relayoutData['autosize'] !== undefined) {
                xRange = beamParams.x_extent;
                yRange = beamParams.y_extent;
            } else if (relayoutData['xaxis.range[0]'] !== undefined
                       && relayoutData['yaxis.range[0]'] !== undefined) {
                xRange = [relayoutData['xaxis.range[0]'],
                          relayoutData['xaxis.range[1]']];
                yRange = [relayoutData['yaxis.range[0]'],
                          relayoutData['yaxis.range[1]']];
            } else {
                return window.dash_clientside.no_update;
            }

            var xLo = Math.min(xRange[0], xRange[1]);
            var xHi = Math.max(xRange[0], xRange[1]);
            var yLo = Math.min(yRange[0], yRange[1]);
            var yHi = Math.max(yRange[0], yRange[1]);
            var xSpan = xHi - xLo;
            var ySpan = yHi - yLo;

            if (xSpan < 5 * bmaj || ySpan < 5 * bmaj) {
                window.Plotly.restyle(gd, {visible: false}, [idx]);
                return window.dash_clientside.no_update;
            }

            // Place at high-x (visually LEFT, since +x is reversed) and
            // low-y corner of the current viewport, with a small inset.
            var bx = xHi - 0.08 * xSpan;
            var by = yLo + 0.08 * ySpan;
            var n = 60;
            var ex = new Array(n), ey = new Array(n);
            var cosPa = Math.cos(bpa * Math.PI / 180);
            var sinPa = Math.sin(bpa * Math.PI / 180);
            // Astronomical PA: 0 = major along +y (north), positive rotates
            // CCW from north in the displayed plot. The overlay axis has
            // +x reversed, so display-CCW is data-CW — sin signs flipped
            // accordingly. Keep in lock-step with plots/overlay._ellipse_xy.
            for (var i = 0; i < n; i++) {
                var t = 2 * Math.PI * i / (n - 1);
                var xr = (bmin / 2) * Math.cos(t);
                var yr = (bmaj / 2) * Math.sin(t);
                ex[i] = bx + xr * cosPa + yr * sinPa;
                ey[i] = by - xr * sinPa + yr * cosPa;
            }
            // Plotly.restyle update values must be wrapped in arrays
            // (one element per trace being updated).
            window.Plotly.restyle(gd,
                {x: [ex], y: [ey], visible: true}, [idx]);
            return window.dash_clientside.no_update;
        }
        """,
        Output("beam-params", "data", allow_duplicate=True),
        Input("overlay-graph", "relayoutData"),
        State("beam-params", "data"),
        prevent_initial_call=True,
    )

    # ---- clientside: vertical "active epoch" marker on the summary plots ---
    # Draws a thin vertical line at the overlay's current epoch on each subplot
    # whose x-axis is epoch. Runs in the browser via Plotly.relayout on the
    # figure's `shapes` (no trace rebuild), so scrubbing epochs is cheap and the
    # user's zoom is preserved (uirevision untouched). Re-fires on summary-figure
    # rebuilds too (a fresh figure comes back with no shapes). Shapes are
    # exclusively ours, so a blanket reset to [] on the non-epoch views is safe.
    # Per-view epoch axes: Position's bottom (x2) is the XY mas plot (NOT epoch),
    # so only its top (x) gets the line; Position Angle is a single epoch panel
    # (x); Flux/Polarization are both-epoch (x + x2).
    app.clientside_callback(
        """
        function(epoch, view, _figure) {
            var wrapper = document.getElementById('summary-graph');
            if (!wrapper) return window.dash_clientside.no_update;
            var gd = wrapper.querySelector('.js-plotly-plot');
            if (!gd || !window.Plotly) return window.dash_clientside.no_update;

            // The Position view's XY panel has no epoch axis to put a line on,
            // so assets/xy_epoch.js squares the points AT this epoch instead.
            // Hand it the value (it ignores every other view).
            if (window.mojaveXY) window.mojaveXY.setEpoch('summary-graph', epoch);

            var epochAxes = {
                'Position': ['x'],
                'Position Angle': ['x'],
                'Flux': ['x', 'x2'],
                'Polarization': ['x', 'x2']
            };
            var axes = epochAxes[view];
            if (!axes || epoch === null || epoch === undefined) {
                window.Plotly.relayout(gd, {shapes: []});
                return window.dash_clientside.no_update;
            }
            var lineStyle = {color: 'rgba(90,90,90,0.65)', width: 1.5};
            var shapes = axes.map(function(ax) {
                var ysuf = ax === 'x' ? 'y' : ax.replace('x', 'y');
                return {type: 'line', xref: ax, yref: ysuf + ' domain',
                        x0: epoch, x1: epoch, y0: 0, y1: 1,
                        line: lineStyle, layer: 'below'};
            });
            window.Plotly.relayout(gd, {shapes: shapes});
            return window.dash_clientside.no_update;
        }
        """,
        Output("epoch-line-dummy", "data"),
        Input("active-epoch", "data"),
        Input("view-picker", "value"),
        Input("summary-graph", "figure"),
        prevent_initial_call=True,
    )

    # ---- clientside: same "active epoch" marker on the RIGHT summary pane ---
    # Only fires when the right pane is showing a summary view (right-pane-mode
    # != "overlay"); mode "overlay" or any non-epoch view resets shapes to [].
    # Mirrors the left-pane callback exactly, reading the right graph + mode.
    app.clientside_callback(
        """
        function(epoch, mode, _figure) {
            var wrapper = document.getElementById('summary-graph-right');
            if (!wrapper) return window.dash_clientside.no_update;
            var gd = wrapper.querySelector('.js-plotly-plot');
            if (!gd || !window.Plotly) return window.dash_clientside.no_update;

            if (window.mojaveXY) {
                window.mojaveXY.setEpoch('summary-graph-right', epoch);
            }

            var epochAxes = {
                'Position': ['x'],
                'Position Angle': ['x'],
                'Flux': ['x', 'x2'],
                'Polarization': ['x', 'x2']
            };
            var axes = epochAxes[mode];
            if (!axes || epoch === null || epoch === undefined) {
                window.Plotly.relayout(gd, {shapes: []});
                return window.dash_clientside.no_update;
            }
            var lineStyle = {color: 'rgba(90,90,90,0.65)', width: 1.5};
            var shapes = axes.map(function(ax) {
                var ysuf = ax === 'x' ? 'y' : ax.replace('x', 'y');
                return {type: 'line', xref: ax, yref: ysuf + ' domain',
                        x0: epoch, x1: epoch, y0: 0, y1: 1,
                        line: lineStyle, layer: 'below'};
            });
            window.Plotly.relayout(gd, {shapes: shapes});
            return window.dash_clientside.no_update;
        }
        """,
        Output("epoch-line-dummy-right", "data"),
        Input("active-epoch", "data"),
        Input("right-pane-mode", "value"),
        Input("summary-graph-right", "figure"),
        prevent_initial_call=True,
    )


#: The Stage-2 "your comments aren't in the notes" warning box.
_STAGE2_WARN_STYLE = {
    "display": "block", "margin": "0 1.25em 0.6em",
    "padding": "0.5em 0.75em", "border": "1px solid #e0a800",
    "borderRadius": "4px", "background": "#fff8e1", "color": "#7a5c00",
}


def _source_from_folder(folder_str: str) -> SourceRef | None:
    folder = Path(folder_str)
    m = _SOURCE_DIR_RE.match(folder.name)
    if not m:
        return None
    return SourceRef(
        source=m.group("source"),
        epoch_min=float(m.group("emin")),
        epoch_max=float(m.group("emax")),
        folder=folder,
    )


