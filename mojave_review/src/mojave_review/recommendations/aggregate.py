"""Aggregate multiple reviewers' *submitted* recommendations for one source.

Stage 3 of the review workflow (admin-only): the builder looks at every
reviewer's submission side-by-side, decides each suggested change, and previews
the result before applying. This module is the **pure logic** — no Dash — so it
is unit-testable:

* :func:`build_aggregation_view` turns the submitted recs + the current model
  into the rows the admin panel renders (one robustness decision per cluster any
  reviewer weighed in on; one accept/reject row per *unique* suggested edit;
  read-only reviewer comments for context).
* :func:`compose_aggregated` turns the admin's decisions back into a single
  :class:`Recommendation` — exactly what ``recommendations/apply.py`` consumes
  for the preview (and, in build-step #4, what ``mojave-apply`` applies).

Robustness default (per cluster): the **majority** of the reviewers who voted
*plus the current model* as one equal vote; a tie defaults to the current
flag. See docs/review_workflow.md.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import pandas as pd

from .schema import ClusterFeedback, Edit, Recommendation


# ---------------------------------------------------------------------------
# Robustness default vote
# ---------------------------------------------------------------------------


def default_final_robust(reviewer_votes: list[bool], current: bool) -> bool:
    """Majority of ``reviewer_votes`` + the current flag as one equal vote;
    ties resolve to ``current``."""
    trues = sum(1 for v in reviewer_votes if v) + (1 if current else 0)
    total = len(reviewer_votes) + 1
    falses = total - trues
    if trues > falses:
        return True
    if falses > trues:
        return False
    return bool(current)


# ---------------------------------------------------------------------------
# Edit identity / description
# ---------------------------------------------------------------------------


def edit_key(e: Edit) -> str:
    """A stable content key so identical edits from different reviewers collapse
    to one decision row. Comments are deliberately excluded from the key."""
    if e.op == "change_clusterID":
        if e.scope == "all_epochs":
            return f"cid|all|{e.from_id}|{e.to_id}"
        return f"cid|single|{_efmt(e.epoch)}|{e.from_id}|{e.to_id}"
    if e.op == "set_use_in_fit":
        if e.scope == "epoch":
            return f"uif|epoch|{_efmt(e.epoch)}|{int(bool(e.value))}"
        return f"uif|single|{_efmt(e.epoch)}|{e.clusterID}|{int(bool(e.value))}"
    return f"{e.op}|{e.scope}|{_efmt(e.epoch)}|{e.clusterID}|{e.from_id}|{e.to_id}|{e.value}"


def _efmt(epoch: float | None) -> str:
    return "" if epoch is None else f"{float(epoch):.4f}"


def _as_int(v: Any, default: int = -1) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def edit_display_key(row: "EditRow") -> tuple:
    """Sort key for the decision table: **reviewer (alphabetical), target ID,
    current ID**, with ``change_clusterID`` still above ``set_use_in_fit``.

    Reviewer-major is what makes the table scannable — the admin reads one
    reviewer's suggestions as a block, against that reviewer's comments — and
    target-before-current groups every feature being merged INTO the same
    cluster together, which is the question actually being decided ("does
    everything these reviewers want folded into cluster 1 belong there?").
    Reviewer decision 2026-11-29.

    A deduped row proposed by several reviewers sorts under the alphabetically
    first of them (``proposers`` is kept sorted for exactly this). ``set_
    use_in_fit`` rows have no from/to pair, so they order by reviewer, cluster,
    then epoch — the analogous reading.

    This is DISPLAY order only. See ``AggregationView.edit_apply_order`` for
    why it must not be the apply order.
    """
    who = (row.proposers[0] if row.proposers else "").lower()
    e = row.edit
    if row.op == "change_clusterID":
        return (0, who, _as_int(e.get("to_id")), _as_int(e.get("from_id")),
                _efmt(e.get("epoch")), row.key)
    return (1, who, _as_int(e.get("clusterID")), _efmt(e.get("epoch")), row.key)


def describe_edit(e: Edit) -> str:
    """A short human-readable label for the decision table."""
    if e.op == "change_clusterID":
        where = "all epochs" if e.scope == "all_epochs" else f"epoch {_efmt(e.epoch)}"
        return f"Re-ID {e.from_id} → {e.to_id} ({where})"
    if e.op == "set_use_in_fit":
        val = bool(e.value)
        if e.scope == "epoch":
            return f"use_in_fit={val} — whole epoch {_efmt(e.epoch)}"
        return f"use_in_fit={val} — cl {e.clusterID} @ {_efmt(e.epoch)}"
    return f"{e.op}/{e.scope}"


# ---------------------------------------------------------------------------
# View dataclasses (what the admin panel renders)
# ---------------------------------------------------------------------------


@dataclass
class RobustnessRow:
    cid: int
    current_robust: bool
    votes: dict[str, bool]          # reviewer -> True/False (only those who opined)
    default_final: bool             # majority(current + votes); tie -> current


@dataclass
class EditRow:
    key: str
    description: str
    op: str
    proposers: list[str]            # alphabetical; [0] is the row's sort reviewer
    edit: dict[str, Any]            # representative edit (asdict form, comment dropped)


@dataclass
class ReviewerComments:
    reviewer: str
    source_comment: str
    cluster_comments: list[tuple[int, str]]
    epoch_comments: list[tuple[str, str]]
    signs_off_robustness: bool = False

    def is_empty(self) -> bool:
        return not (self.source_comment or self.cluster_comments
                    or self.epoch_comments or self.signs_off_robustness)


@dataclass
class AggregationView:
    source: str
    submissions: list[tuple[str, str]]      # (reviewer, when)
    reviewers: list[str]
    robustness_rows: list[RobustnessRow]
    edit_rows: list[EditRow]           # DISPLAY order (see edit_display_key)
    comments: list[ReviewerComments]
    # APPLY order — deliberately NOT the display order. change_clusterID edits
    # chain: a reviewer who proposes 36→24 and then 24→1 means "fold 36 into
    # 24, then all of that into 1", and applying those two in the other order
    # leaves a cluster 24 behind. apply_recommendation walks rec.edits strictly
    # in sequence, so the apply order has to stay the order the edits were
    # SUBMITTED in (first-seen, change_clusterID before set_use_in_fit), which
    # keeps each reviewer's chain contiguous and in their intended sequence.
    # Re-sorting the table for readability must not silently change what the
    # apply produces — hence two orderings.
    edit_apply_order: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.submissions

    def edit_rows_in_apply_order(self) -> list[EditRow]:
        """``edit_rows`` re-ordered to the sequence Apply actually walks.

        The ledger uses this rather than the table's order: it records what a
        run DID, and a chain only makes sense read in the order it executed
        (``36 → 24`` before ``24 → 1``). Rows that were not accepted aren't in
        the apply sequence at all — they keep their first-seen position, which
        is the same submission order the rest of the list is in.
        """
        if not self.edit_apply_order:
            return list(self.edit_rows)
        by_key = {r.key: r for r in self.edit_rows}
        ordered = [by_key[k] for k in self.edit_apply_order if k in by_key]
        seen = {r.key for r in ordered}
        # Belt-and-braces: a row missing from edit_apply_order would otherwise
        # vanish from the ledger, which is the one place that must be complete.
        ordered += [r for r in self.edit_rows if r.key not in seen]
        return ordered

    def store_payload(self) -> dict[str, Any]:
        """Minimal JSON for the dcc.Store the compose step reads back: the
        per-key edit dicts and their apply order, plus each robustness row's
        computed default.

        ``rob_defaults`` exists for the draft autosave: it records only the
        picks that DIFFER from what a freshly built panel renders, so merely
        opening a source doesn't write a draft file full of defaults (and
        ``Stage3Draft.is_empty`` stays a meaningful "nothing to keep")."""
        return {
            "source": self.source,
            "edits": {row.key: row.edit for row in self.edit_rows},
            # apply order, not the table's row order (see edit_apply_order)
            "edit_order": (self.edit_apply_order
                           or [row.key for row in self.edit_rows]),
            "rob_defaults": {
                str(row.cid): ("robust" if row.default_final else "non-robust")
                for row in self.robustness_rows
            },
        }


# ---------------------------------------------------------------------------
# Build the view
# ---------------------------------------------------------------------------


def _current_robust_map(current_df: pd.DataFrame | None) -> dict[int, bool]:
    out: dict[int, bool] = {}
    if current_df is None or "clusterID" not in getattr(current_df, "columns", []):
        return out  # unknown current flags → default to robust via cur.get(cid, True)
    for cid, sub in current_df.groupby("clusterID"):
        out[int(cid)] = bool(sub["robust"].astype(bool).iloc[0])
    return out


def build_aggregation_view(
    source: str,
    submitted_recs: list[Recommendation],
    current_df: pd.DataFrame,
) -> AggregationView:
    cur = _current_robust_map(current_df)
    reviewers = [r.reviewer or "(unknown)" for r in submitted_recs]
    submissions = [
        (r.reviewer or "(unknown)", (r.updated_at or "")[:16].replace("T", " "))
        for r in submitted_recs
    ]

    # --- robustness votes, per cluster any reviewer opined on ---------------
    votes_by_cid: dict[int, dict[str, bool]] = {}
    for r in submitted_recs:
        if r.no_robustness_changes:
            continue  # "robust flags as-is" — no per-cluster vote
        for cid_str, cf in r.cluster_feedback.items():
            if cf.recommended_robust is None:
                continue
            try:
                cid = int(cid_str)
            except (TypeError, ValueError):
                continue
            votes_by_cid.setdefault(cid, {})[r.reviewer or "(unknown)"] = \
                bool(cf.recommended_robust)

    robustness_rows: list[RobustnessRow] = []
    for cid in sorted(votes_by_cid):
        votes = votes_by_cid[cid]
        current_robust = cur.get(cid, True)
        robustness_rows.append(RobustnessRow(
            cid=cid,
            current_robust=current_robust,
            votes=votes,
            default_final=default_final_robust(list(votes.values()), current_robust),
        ))

    # --- unique edits, first-seen order, change_clusterID before use_in_fit -
    edit_map: dict[str, EditRow] = {}
    seen_order: list[str] = []
    for r in submitted_recs:
        who = r.reviewer or "(unknown)"
        for e in r.edits:
            k = edit_key(e)
            if k not in edit_map:
                d = asdict(e)
                d.pop("comment", None)
                edit_map[k] = EditRow(
                    key=k, description=describe_edit(e), op=e.op,
                    proposers=[who], edit=d,
                )
                seen_order.append(k)
            elif who not in edit_map[k].proposers:
                edit_map[k].proposers.append(who)

    for row in edit_map.values():
        row.proposers.sort(key=str.lower)

    def _apply_order(k: str) -> tuple[int, int]:
        return (0 if edit_map[k].op == "change_clusterID" else 1, seen_order.index(k))

    edit_apply_order = sorted(edit_map, key=_apply_order)
    edit_rows = sorted(edit_map.values(), key=edit_display_key)

    # --- read-only reviewer comments ---------------------------------------
    comments: list[ReviewerComments] = []
    for r in submitted_recs:
        cc = [(int(cid), cf.comment) for cid, cf in r.cluster_feedback.items()
              if cf.comment.strip()] if r.cluster_feedback else []
        try:
            cc.sort()
        except TypeError:
            pass
        ec = [(ep, fb.comment) for ep, fb in r.epoch_feedback.items()
              if fb.comment.strip()] if r.epoch_feedback else []
        rc = ReviewerComments(
            reviewer=r.reviewer or "(unknown)",
            source_comment=r.source_comment.strip(),
            cluster_comments=cc,
            epoch_comments=ec,
            signs_off_robustness=bool(r.no_robustness_changes),
        )
        if not rc.is_empty():
            comments.append(rc)

    return AggregationView(
        source=source, submissions=submissions, reviewers=reviewers,
        robustness_rows=robustness_rows, edit_rows=edit_rows, comments=comments,
        edit_apply_order=edit_apply_order,
    )


# ---------------------------------------------------------------------------
# Compose decisions -> a single Recommendation (preview + apply input)
# ---------------------------------------------------------------------------


def compose_aggregated(
    source: str,
    reviewer: str,
    *,
    robustness_finals: dict[int, bool],     # cid -> True/False (— omitted)
    robustness_reasons: dict[int, str],
    accepted_edit_keys: list[str],
    edit_reasons: dict[str, str],
    store_payload: dict[str, Any],
) -> Recommendation:
    """Build the aggregated :class:`Recommendation` from the admin's decisions.

    Edits are emitted in ``store_payload['edit_order']`` (change_clusterID
    before set_use_in_fit) so the apply order is deterministic and matches what
    the panel showed."""
    cluster_feedback: dict[str, ClusterFeedback] = {}
    for cid, final in robustness_finals.items():
        if final is None:
            continue
        cluster_feedback[str(int(cid))] = ClusterFeedback(
            recommended_robust=bool(final),
            comment=(robustness_reasons.get(cid, "") or "").strip(),
        )

    edits_by_key = (store_payload or {}).get("edits", {})
    order = (store_payload or {}).get("edit_order", list(accepted_edit_keys))
    accepted = set(accepted_edit_keys)
    edits: list[Edit] = []
    for k in order:
        if k not in accepted or k not in edits_by_key:
            continue
        d = dict(edits_by_key[k])
        d["comment"] = (edit_reasons.get(k, "") or "").strip()
        edits.append(Edit.from_dict(d))

    return Recommendation(
        source=source, model="current", reviewer=reviewer,
        source_comment="", no_robustness_changes=False,
        cluster_feedback=cluster_feedback, epoch_feedback={}, edits=edits,
    )


# ---------------------------------------------------------------------------
# Stage-3 ledger entry (markdown for notes/<source>.md)
# ---------------------------------------------------------------------------


def _flag(b: bool) -> str:
    return "Robust" if b else "Non-robust"


def reviewer_comments_block(comments: str) -> list[str]:
    """The trailing "Reviewer comments:" lines of a Stage-3 ledger entry.

    EVERY Stage-3 ledger renderer ends with this: a round's reviewer comments
    must reach notes/<source>.md whether the round applied decisions, finalized
    with no changes, or was flagged for discussion. (The apply-with-decisions
    entry omitted them until 2026-08-05 — the comments were simply lost, since
    the submissions get archived out of ``submitted/`` right after. Keep the
    block shared so a future path can't drop it again.) Empty in / nothing out.
    """
    c = (comments or "").strip()
    return ["", "Reviewer comments:", c] if c else []


def stage3_no_change_ledger_entry(
    view: AggregationView,
    *,
    finalized_by: str,
    date: str,
    run_index: int = 1,
    comments: str = "",
) -> str:
    """Ledger entry for the Stage-3 apply path when there are no aggregated
    decisions — the admin reviewed the submissions and accepted the current
    model as-is, so nothing in ``Results/`` is touched. The submissions are
    still archived to ``considered/`` and any pending reviewer comments are
    folded into this entry so they survive into ``notes.md``.

    Heading matches ``stage3_ledger_entry`` ("Stage 3 reconciliation
    (run N …)") so run numbering stays consistent and the history reads
    uniformly whether or not a run changed anything."""
    considered = ", ".join(f"{rv} ({when})" for rv, when in view.submissions) or "—"
    lines = [
        f"### {date} — Stage 3 reconciliation (run {run_index}, "
        f"finalized by {finalized_by}) — no changes",
        f"Considered: {considered}",
        "Current model accepted as final; no robustness changes or edits applied.",
    ]
    return "\n".join(lines + reviewer_comments_block(comments))


def stage3_ledger_entry(
    view: AggregationView,
    *,
    finals: dict[int, bool],          # cid -> True/False ("—" omitted = keep current)
    rob_reasons: dict[int, str],
    accepted_keys: list[str],
    edit_reasons: dict[str, str],
    applied_by: str,
    date: str,
    backup_ref: str,
    run_index: int = 1,
    comments: str = "",
) -> str:
    """Render the append-only "Decisions & applied history" entry recording
    both what was **accepted ✓** and what was **rejected ✗**, with reasons and
    proposers — the human-readable suggested-vs-applied record.

    ``run_index`` numbers repeated Stage-3 applications on the same source
    (run 1, run 2, …) so the sequential history is easy to scan.

    ``comments`` are the round's reviewer comments (``notes.render.
    unrecorded_notes_seed``), appended verbatim. They belong here because this
    is the last moment they exist in ``submitted/``: applying archives the
    submissions to ``considered/``, after which nothing in the app surfaces
    them. The votes / reasons rendered above are the ADMIN's decisions, not the
    reviewers' prose — they are not a substitute."""
    accepted = set(accepted_keys)
    considered = ", ".join(f"{rv} ({when})" for rv, when in view.submissions) or "—"
    lines = [
        f"### {date} — Stage 3 reconciliation (run {run_index}, "
        f"applied by {applied_by}) — {backup_ref}",
        f"Considered: {considered}",
    ]

    if view.robustness_rows:
        lines.append("")
        lines.append("Robustness:")
        for r in view.robustness_rows:
            final = finals.get(r.cid)
            if final is None:
                final = r.current_robust            # "—" → keep current
            changed = bool(final) != bool(r.current_robust)
            tag = (f"✓ (changed from {_flag(r.current_robust)})" if changed
                   else "— (kept)")
            extras: list[str] = []
            supporters = [rv for rv, v in r.votes.items() if bool(v) == bool(final)]
            dissenters = [(rv, v) for rv, v in r.votes.items()
                          if bool(v) != bool(final)]
            if supporters:
                extras.append(f"supported by {', '.join(supporters)}")
            for rv, v in dissenters:
                extras.append(f"{rv} suggested {_flag(v)} ✗")
            reason = (rob_reasons.get(r.cid) or "").strip()
            if reason:
                extras.append(f"reason: {reason}")
            tail = (" — " + "; ".join(extras)) if extras else ""
            lines.append(f"- cl {r.cid} → {_flag(final)} {tag}{tail}")

    if view.edit_rows:
        lines.append("")
        # Apply order, NOT the panel table's reviewer/target sort: this entry
        # is the record of what the run did, and a chained re-ID is only
        # readable in the sequence it executed.
        lines.append("Cross-ID / use-in-fit (in applied sequence):")
        for e in view.edit_rows_in_apply_order():
            acc = e.key in accepted
            mark = "✓ accepted" if acc else "✗ not applied"
            reason = (edit_reasons.get(e.key) or "").strip()
            tail = f" — reason: {reason}" if reason else ""
            lines.append(f"- {e.description} {mark} "
                         f"({', '.join(e.proposers)}){tail}")

    return "\n".join(lines + reviewer_comments_block(comments))
