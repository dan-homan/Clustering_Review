# Review workflow & per-source notes

How sources move from a first look to a finalized model, and how the
human-readable record is kept alongside the machine-applicable recommendations.
This is the reference for the aggregation / note-keeping feature. **All four
build-order steps are now implemented** (see "Build order" at the bottom); the
on-disk paths and formats below describe the shipped behavior.

## Two layers

- **Structured layer (machine-applicable).** The recommendation JSON files and
  `mojave-apply`. This is what the app produces and what gets applied to
  `Results/`.
- **Narrative layer (human lab-notebook).** `notes/<source>.md`, one file per
  source, alongside `recommendations/`. The durable, human-readable story.

**Core principle: the notes file holds only *durable* content.** In-flight
suggestions are never written into it. The volatile "what are people currently
suggesting" view is rendered live by the app from the submitted JSON; only the
**decision snapshot** (taken when the admin aggregates + applies) is persisted
to the notes ledger. This is what keeps resubmissions from cluttering the record
while still giving a permanent trace of what was decided and why.

## On-disk layout (shared Drive, alongside `recommendations/`)

```
notes/
  <source>.md                         ← human lab-notebook (durable only)
recommendations/<source>/
  current/<slug>.json                 ← private autosaved draft
  submitted/<slug>.json               ← live suggestion (mutable; resubmit overwrites)
  stage3/aggregated.json              ← transient: the composed rec staged for apply
                                        (mojave-apply moves it to applied/)
  stage3/draft_<admin-slug>.json      ← the admin's IN-PROGRESS aggregation decisions
                                        (autosaved; cleared when the round is applied)
  applied/<YYYY-MM-DD>__<stem>.json   ← archive of every applied rec (flat; existing
                                        mojave-apply scheme). Stage-3 applies land
                                        here as <date>__aggregated.json
  considered/<YYYY-MM-DD>/<slug>.json ← the reviewer submissions folded into a Stage-3
                                        reconciliation, moved out of submitted/ on apply
  late_submissions/<slug>.json        ← record only: submitted against an ALREADY
                                        finalized source, so never acted on. Nothing
                                        in the app reads this folder
Results/<source>_<emin>-<emax>/
  history.txt                         ← terse machine log (existing)
```

`<source>` here is the bare designation (e.g. `0003-066u`), matching the
recommendations tree.

## A finalized source is closed to reviewer recommendations

Once Stage 3 is applied the source is done. It is not revisited unless there is
a strong reason agreed beforehand, and reopening it is the admin's call — so for
an ordinary reviewer `final` is a **locked** phase, exactly like the `stage1` /
`stage2` phases where the baseline is still being built
(`store.LOCKED_PHASES`). The panel greys out with a reason, the Submit / Reset
buttons are hidden, and `_do_submit` / `_autosave` refuse the write server-side
so a stale client can't persist one either. `--admin` is never locked.

**Why it's enforced.** It wasn't, until 2026-12-08, and 49 submissions
accumulated on 42 finalized sources — each one a recommendation no Stage-3 round
would ever see, because applying had already archived that round's
`submitted/*.json` into `considered/`. They came from reviewers who didn't
realise a source had been finalized, from telecon notes recorded afterwards, and
from browsers still open on a source whose round had just been applied (18 of
the 49 were a re-submit by a reviewer the very same round had already
considered). They also inflated the picker's `[final − M]` badge and surfaced
`Rec: <slug>` entries on closed sources.

**Visualize recommendations is disabled too**, on the same predicate. The
panel lock stops a reviewer *writing*, but `_load_for_source` still loads their
`current/` draft into the panel's stores, and `_resolve_df_for_plot` composes
the pending rec from that live state — so without this a reviewer could keep
rendering a draft they can no longer finish or submit, which looks exactly like
the live model. The checkbox greys out with `(source closed)` on its label and
the resolver refuses server-side.

Those 49 were retired to `<source>/late_submissions/` (manifest:
`recommendations/_admin/late_submissions_2026-12-08.txt`), deliberately **not**
folded into `notes/<source>.md`: a suggestion nobody acted on would confuse the
decision record, which is the same reasoning as the core principle above.
Reviewer decision 2026-12-08.

Two sources (`1504+377u`, `2023+335u`) carry open submissions and are *not*
finalized — they were dropped from the sample, so their Stage 3 never happened.
They have no `Results/` folder, so they never appear in the picker; their
submissions stand as their own record and are left alone.

## `notes/<source>.md` template

Thematic on top (current state), append-only ledger at the bottom (history).
Chronology lives **only** in the ledger so it doesn't muddy the top. Sections
are delimited by HTML-comment markers so tooling can update one section without
disturbing hand-written prose:

```markdown
# <source>  (<emin>–<emax>)
Status: Stage 3 done · applied <date>

## Stage 1 — Brief review
<!-- stage1:begin -->
…flags: core ID, jet direction, maxGap…
<!-- stage1:end -->

## Stage 2 — Baseline model
<!-- stage2:begin -->
…method: --complex/--editN, cross-IDs done; robustness recommendations…
<!-- stage2:end -->

## Decisions & applied history
<!-- ledger:begin -->
### <date> — Stage 3 reconciliation (applied by <admin>) — backup_NNN
Considered: alice (<when>), bob (<when>)

Robustness:
- cl 2 → Non-robust ✓ (changed from Robust) — supported by alice, bob; reason: …
- cl 3 → Robust — (kept) — alice suggested Non-robust ✗; reason: …

Cross-ID / use-in-fit (in applied sequence):
- Re-ID 4 → 2 (all epochs) ✓ accepted (alice, bob) — reason: …
- use_in_fit=False — whole epoch 2003.10 ✗ not applied (alice)
<!-- ledger:end -->
```

- **Status** is a free-text line set by the app: `Stage 1 done`,
  `Stage 2 in progress`, `Stage 2 done` (the two Stage-2 save buttons), and
  `Stage 3 done · applied <date>` (the aggregation Apply). Seeded baselines may
  carry a richer `Stage 2 done · baseline by <name> <date>`.
- **Stage 1 / Stage 2** are human prose (seeded from the Google doc; the builder
  updates Stage 2 going forward).
- The **ledger** is append-only, rendered by `aggregate.stage3_ledger_entry`
  (records accepted ✓ and rejected ✗ with reasons + proposers) and written by
  the aggregation Apply — never by hand.
- **Reviewer comments always land in the ledger.** Every Stage-3 ending
  (apply-with-decisions, finalize-with-no-changes, Needs Discussion) appends the
  round's reviewer comments as a `Reviewer comments:` block. This is the *only*
  durable home for that prose: applying archives `submitted/*.json` to
  `considered/<date>/`, and nothing in the app reads it back. The accept/reject
  reasons above it are the **admin's** decisions and are not a substitute.
  Comments already written in the file (a pasted dated note, the Stage-2
  submission summary) are not repeated; a reworded one is recorded again, since
  the point is to preserve the reviewer's own words.
  *History: `stage3_ledger_entry` took no comments before 2026-08-05, so every
  apply-with-decisions lost them. `mojave-review-audit-notes` rebuilds the set
  from the archives and reports (`--apply`: appends) whatever is missing.*
- **Open submissions are not a gap.** While a source is awaiting Stage 3 its
  comments live in `submitted/` and are rendered live under "Open suggestions"
  — durable recording is Stage 3's job, so leaving them there is the design,
  not an omission. The audit reports them separately from lost ones and never
  writes them. This includes a review submitted after a source was finalized:
  it waits for the next Stage-3 round like any other open work.
- **Stage 2 has no automatic record.** A Stage-2 apply writes no ledger entry
  and the Stage-2 prose is hand-written, so the builder's own comments reach
  the notes only if they put them there. "Save & set Stage 2 done" warns when
  they haven't and offers to append them
  (`notes.audit.builder_comments_missing`).

## Feature IDs make a finalized source read-only by default

Once a source is `final` the app shows the pipeline's `featureID` numbering
rather than `clusterID` — those are the numbers that get published — and in
that mode **recommendations and Stage-3 decisions are disabled**. Every edit,
vote and JSON key is a clusterID, and the feature relabel does not preserve the
reserved ids the code branches on, so a decision must never be composed against
feature numbers. A reviewer or admin ticks **"Show cluster IDs"** in the header
to make the panels live again.

Stage 1 / Stage 2 / open sources default to `clusterID`, so live review work is
unaffected. The toggle is still available there (the column exists on nearly
every source), and is disabled outright on a model whose CSV has no `featureID`
column — every `backups/` CSV, and any pre-2026-12 run. The 📝 dated-note box
stays editable in both modes: it writes prose into `notes/<source>.md`, not a
decision. Design details in `CLAUDE.md` § Feature IDs. Reviewer decision
2026-12-07.

## Lifecycle / stages

- **Stage 1 — brief review.** Quick flags. Seeded from the Google doc. (Future:
  a pure-text entry field in the app for brand-new sources — see TODO.)
- **Stage 2 — baseline model.** One person builds the model others will see
  (pipeline run: `--complex` from `recommend_c.py` / per-window N from the
  Window-N review's `--N_win_file` / cross-IDs), writes the Stage 2 prose,
  then in the app makes their *own* recommendation (robustness + any post-fit
  cross-IDs), **Submits**, and **`mojave-apply`s** it (a no-change one uses the
  no-op fast path). That apply finalizes the `current` model and **concludes
  Stage 2**. Seeded for the ~100 done sources; going forward the builder updates
  Stage 2 via the app during their apply round. Full step-by-step under
  "Stage-2 procedure (builder)" below.
- **Stage 3 — aggregation.** Other reviewers submit suggestions via the app
  (→ `submitted/`). An admin reviews them side-by-side, accepts/rejects each
  edit with a one-line reason, previews the aggregated model, and applies →
  final model + ledger entry.
- **Revisit.** Reopening a finalized source is just another cycle: new
  submissions land in `submitted/`; the next aggregation Apply appends a fresh
  dated ledger block and re-stamps `Status:` to `Stage 3 done · applied <date>`.

## Workflows

- **Seed (one-time).** Export the Google doc as Markdown/text; an importer parses
  the regular per-source structure (`<source>` / `Step 1 …` / `Step 2 …` /
  `Step 3 …` / `DCH <date>` / `uploaded` / `Next…`) and writes
  `notes/<source>.md` with Stages 1–2 populated.
- **Reviewer.** Unchanged: submit via the (hosted) app; their latest submission
  shows live to others. No markdown editing, ever.
- **Builder (Stage 2).** After building a baseline, edits the Stage 2 field in
  the app; saving writes that section of the `.md`. The build itself follows
  the "Stage-2 procedure (builder)" steps below.
- **Admin (aggregation, run from a LOCAL copy of the app where `mojave-apply`
  can write `Results/`).** In the admin-only "🧩 Aggregate reviews (Stage 3)"
  panel: per-cluster **Final** robustness picker (default = majority of reviewer
  votes + current, ties → current) + accept/reject each edit, each with an
  optional reason → tick **"Preview aggregated"** to see the composed model on
  the plots → **Apply aggregated…** (confirm modal → one-click `mojave-apply`).
  Needs `find_clusters.py` reachable (`$MOJAVE_CODE` or `<results-dir>/..`) and
  `$MOJAVE_DATA` for plot regen.
  Decisions **autosave** to `stage3/draft_<admin-slug>.json`, so reconciling a
  source can be interrupted — switch models to compare, move to another source,
  close the app — and picked up where it was left. See "Stage-3 drafts" below.
  The cross-ID table reads **by reviewer, then target ID, then current ID**;
  what it applies is a different order — see "Edit ordering" below.

## Stage-2 procedure (builder)

The build steps the Stage-2 baseline owner runs before submitting + applying
their recommendation. As of 2026-06 this replaces the interactive `--editN`
matplotlib session with the app's Window-N review + `find_clusters.py
--N_win_file`, and adds the `recommend_c.py` `--complex` recommender.

1. **Recommend `--complex`.** From the results parent directory, run
   `python ../Nestimate/recommend_c.py <source>` against the existing
   (any-complex) run. The default is a trained classifier; `--rule` prints the
   interpretable slope rule instead. When the recommended `--complex` differs
   from the last run, it prints a ready-to-paste re-run command (old
   `run_string.txt` with `--complex` swapped, `--editN`/`--recalc_IDs`
   stripped, `--show_results` appended).
2. **Re-run if needed.** If the recommended `--complex` differs, re-run
   `find_clusters.py` with the new value (use the printed command). Skip when
   the recommendation matches the current run.
3. **Adjust N per window in the app.** Use the **🔢 Window-N review** panel
   (admin) — the `--editN` replacement — to set Ncluster per window. Choices
   autosave to `<recs>/<source>/nwin_edits/nwin_choices.json`.
4. **Generate the apply command.** Hit **"Generate rerun command"** in the
   panel to get the `find_clusters.py … --N_win_file <…>/nwin_choices.json`
   string (`--recalc_IDs` is added so cross-window labels re-match), and run it
   in the production working directory. Cached `cluster_fits/` make this fast.
5. **Make ID / robustness / use-in-fit edits in the app.** With the model
   rebuilt, make post-fit cross-ID, robustness, and use-in-fit edits in the
   recommendations panel.
6. **Submit.** **Submit** the recommendation (→ `submitted/<slug>.json`).
7. **Apply (Stage-2 baseline apply).** Use **"Generate baseline apply command
   (Stage 2)"** to get the `mojave-apply --recommendation <own JSON>` command
   and run it in a terminal. This finalizes the `current` model, archives the
   submission out of `submitted/`, updates the Stage-2 prose + `Status:`, and
   writes `history.txt`. It writes **no ledger entry** (that is Stage 3 only;
   see below). A no-change apply uses the no-op fast path.

## Two kinds of apply — the ledger is Stage 3 only

Both Stage 2 and Stage 3 end in a `mojave-apply`, but they are recorded
**differently** so the "Decisions & applied history" ledger stays a pure log of
the multi-reviewer reconciliation (decision: option A):

- **Stage 2 — baseline apply** (the builder applying their *own* single
  submission to finalize the baseline). Recorded in the `Status:` line
  ("baseline by <name>, applied <date>"), the **Stage 2** prose section, and
  `history.txt`. It does **NOT** write a ledger entry. Apply archives the
  builder's submission out of `submitted/`, so it never resurfaces as a Stage 3
  open suggestion.
- **Stage 3 — aggregation apply** (the admin reconciling *multiple* reviewers'
  submissions, via the aggregation UI). This is the **only** thing that writes
  the ledger.

How the tooling tells them apart: the **action**, not a status string. A plain
`mojave-apply` of the builder's own submission (CLI, or any non-aggregation
apply) is Stage 2 and writes no ledger entry. The aggregation panel's "Apply
aggregated…" is Stage 3 and is the only path that calls
`stage3_ledger_entry` + `append_ledger`.

## The Stage 3 apply: one event, multiple outputs

A single admin (aggregation) "Apply" (`ui/callbacks._apply_aggregated`) produces:

1. The applied model — via `mojave-apply` run as a synchronous subprocess (new
   CSV backup, regenerated plots, the terse **`history.txt`** entry, and the
   composed rec archived to `applied/<date>__aggregated.json`).
2. The narrative **ledger entry** appended to `notes/<source>.md` (the decision
   snapshot: applied ✓ / deferred ✗ with reasons), and `Status:` bumped to
   `Stage 3 done · applied <date>`.
3. The **considered-submissions archive**: the reviewer submissions folded in
   are moved `submitted/<slug>.json` → `considered/<date>/<slug>.json` — they
   leave "open suggestions" and the `Rec:` dropdown, but the full submissions
   (comments and all) are preserved for later. A later re-submission writes a
   fresh `submitted/<slug>.json` and reappears as open.

`history.txt` and the `.md` ledger are both kept (terse machine log + human
narrative), written from the same Stage 3 apply event. If the `mojave-apply`
subprocess fails, nothing else is changed (it is fail-safe before any
destructive write); the failure output is surfaced in the panel.

4. The **Stage-3 drafts are cleared** — see below.

## Edit ordering: the table's order is not the apply order

The cross-ID / use-in-fit table sorts for *reading*: `change_clusterID` rows
above `set_use_in_fit`, then **reviewer (alphabetical) → target ID → current
ID** (`aggregate.edit_display_key`). One reviewer's suggestions form a block —
scannable against that reviewer's comments — and within it everything being
folded into the same cluster sits together, which is the question actually
being decided. Deduped rows (several reviewers proposing the same edit) sort
under the alphabetically first proposer. `set_use_in_fit` rows have no from/to
pair, so they read reviewer → cluster → epoch.

What gets **applied** is a different list: `AggregationView.edit_apply_order`,
published as the store payload's `edit_order` and consumed by
`compose_aggregated`. It stays **first-seen (submission) order**, because
`change_clusterID` edits chain. A reviewer proposing `36 → 24` and then
`24 → 1` means "fold 36 into 24, then all of that into 1"; applying those two
in the other order folds 24 into 1 first and then parks 36 on the now-empty 24,
leaving a cluster the reviewer meant to dissolve. `apply_recommendation` walks
`rec.edits` strictly in sequence, so submission order is what keeps each
reviewer's chain contiguous and in their intended sequence.

This is not hypothetical — `mll` on `2200+420u` proposes `51 → 37` *and*
`37 → 51` *and* `51 → 62`. Re-sorting the table for readability must never
change what Apply produces, so the two orderings are kept apart and the panel
says so under the table's heading. The ledger entry narrates the **apply**
order (`AggregationView.edit_rows_in_apply_order`), since it records what the
run did and a chain is only readable in the sequence it executed; not-accepted
rows are in no apply sequence and keep their submission position.

## Stage-3 drafts (`stage3/draft_<admin-slug>.json`)

Reconciling a source is not a single sitting. The admin flips between models to
see what a reviewer meant, jumps to another source, comes back tomorrow — and
the aggregation panel rebuilds its rows from scratch on every source change, ↻
Reload and incoming submission. So the decisions are **autosaved to disk**
(`recommendations/<source>/stage3/draft_<admin-slug>.json`,
`recommendations/stage3_draft.py`) and restored by `_build_agg_panel`:

- **What persists**: the per-cluster Final picks, their reasons, the per-edit
  Accept checkboxes and their reasons, and the 📝 dated-note textarea. *Not* the
  "Preview aggregated on plots" checkbox — that changes what the plots show, so
  it starts off every time.
- **When it saves**: dropdowns and checkboxes immediately; free text on **blur**
  (the same commit-on-blur the recommendations panel uses for comments). The
  note box has its own callback keyed on its blur alone, so a panel rebuild can
  never carry the outgoing source's prose onto the incoming one.
- **Only non-default picks are stored.** `AggregationView.store_payload()`
  publishes `rob_defaults` (each row's computed majority default) and the
  autosave records a Final only where the admin's pick differs. Merely opening
  a source therefore leaves no file behind, and an "empty" draft deletes itself
  rather than being written.
- **One file per admin** (`draft_<slug>.json`), so two admins on one source
  don't clobber each other. It lives under `recommendations/`, so it rides the
  normal server sync.
- **Never invalidated by changing data.** A new submission, a withdrawn vote, a
  re-keyed edit, a re-applied model: the draft is matched by cluster id / edit
  key when the panel re-renders, stale keys are ignored, and everything that
  still exists keeps its pick. Losing an admin's work to a data change would be
  worse than restoring a pick they can see and change.
- **Cleared when the round concludes**, and only then — otherwise the next round
  would open pre-filled with the last one's decisions. Two endings, two call
  sites of `stage3_draft.delete_drafts`: the in-app "no changes" finalize
  (`_apply_aggregated`), and `mojave-apply --stage3-meta`
  (`cli/apply._apply_stage3_meta`). The cut-n-paste path clears at the
  *commit*, not when the app generates the command — an admin who never runs
  the command keeps their work. `stage3/aggregated.json` is not a draft and is
  untouched.
- **Note on the 📝 box**: it used to re-seed from pending reviewer comments on
  every source change, which threw away hand-trimmed prose the same way. The
  saved draft now wins; **↻ Reseed from submissions** is the explicit way back
  to the generated text (it already warns that it discards edits). Both ways
  the prose stops being in progress — reseeding it away, and **➕ Add dated
  note to log** consuming it into the ledger — clear `note_text` from the
  draft, keeping the decisions. Neither fires a blur (both replace the box
  programmatically), so without that the next visit would resurrect text the
  admin had already discarded or recorded.

## In-app surfacing

The app renders `notes/<source>.md` (Stages 1–2 + ledger) in a panel/tab, plus
the **live open-suggestions** rendered from `submitted/*.json`, so reviewers see
the context and each other's current input while they work. The live
open-suggestions are never written to the file.

## Build order (all implemented)

1. ✅ **Notes substrate** — `notes/` + the `.md` template + a read-only in-app
   notes panel + the Google-doc seed importer (`notes/`, `cli/notes.py`).
2. ✅ **Builder Stage 2 editor** — admin app field → `.md` Stage 2 section, with
   two save buttons setting `Stage 2 in progress` / `Stage 2 done`.
3. ✅ **Aggregation UI** (admin/local) — side-by-side accept/reject + a live
   "Preview aggregated" toggle (`recommendations/aggregate.py`, `ui/aggregation.py`).
4. ✅ **Apply integration** — "Apply aggregated…" → confirm modal → one-click
   `mojave-apply` subprocess → ledger write + considered-submissions archive
   (`ui/callbacks._apply_aggregated`, `aggregate.stage3_ledger_entry`,
   `store.archive_considered_submissions`).

## TODO / future

- **Stage 1 entry for brand-new sources:** a pure-text field in the app to author
  Stage 1 when a source first appears (not needed yet).
- Optionally prefer CSV-borne uncertainty columns over app-computed ones (see
  `docs/uncertainty_estimates.md`) — unrelated, noted for the same future pass.
