# MOJAVE Cluster Review

Two related but distinct things:

1. **The clustering pipeline** — `cluster_code.py` (~6000 LOC, pipeline +
   interactive matplotlib review) and `find_clusters.py` (CLI driver). Produce
   per-source results under `Results/`.
2. **`mojave_review/`** — a pip-installable Dash web app that inspects those
   saved results and captures structured *recommendations*. It loads the
   pipeline's data products but **never** runs new clustering and **never**
   writes back into `Results/`.

Deeper design rationale lives in `docs/` (`review_workflow.md`,
`plot_conventions.md`, `product_decisions.md`, `uncertainty_estimates.md`,
`astrometric_reference.md`, `deployment_phase2.md`). Keep those in sync when behavior changes; keep this
file terse.

## Repository layout

```
Clustering_Review/
├── cluster_code.py              # pipeline + interactive matplotlib review
├── find_clusters.py             # CLI driver → Results/<source>_<emin>-<emax>/
├── Results/                     # one folder per source (mirror of Drive)
│   └── <source>_<emin>-<emax>/
│       ├── <prefix>.merged_win_results.csv          # main per-(epoch,clusterID) table
│       ├── <prefix>.merged_win_results.plotdata.npz # epoch_info + raw clean components
│       ├── <prefix>.summary_plots.pdf / .epoch_overplots.mp4  # reference renders (read-only)
│       ├── backups/backup_NNN_*.{csv,pdf,mp4,json,txt}    # prior models (NO npz)
│       ├── alt_models/alt_model_<tag>_*.{csv,npz,json,txt} # optional alt models (WITH npz)
│       ├── cluster_fits/                                  # per-window cluster fits
│       ├── config_win.json / history.txt / run_string.txt
└── mojave_review/               # the web app (pip-installable)
    ├── pyproject.toml
    └── src/mojave_review/
        ├── cli.py               # `mojave-review` entry point
        ├── app.py               # Dash factory (assets_folder → pkg dir; page router)
        ├── projects.py          # multi-project registry + WSGI dispatcher
        ├── data/
        │   ├── loader.py        # source/model discovery, CSV+NPZ load
        │   ├── feature_ids.py   # featureID = DISPLAY relabel of clusterID
        │   ├── window_fits.py   # cluster_fits/*.npz loader + nwin_choices store
        │   ├── fits_cache.py    # MOJAVE URL + on-disk FITS cache
        │   ├── source_params.py # per-source redshift from source_run_param.csv
        │   ├── astrometry.py    # absolute core positions from astrometry_mojave.dat
        │   ├── difficulty.py    # per-source difficulty score + stars
        │   ├── assignments.py   # _admin/assignments.json store + balancer
        │   ├── xviii.py         # Paper XVIII MRT parser → our cluster_df schema
        │   └── MOJAVE_XVIII_apjac230ft4_mrt.txt  # bundled XVIII Gaussian-fit table
        ├── plots/
        │   ├── summary.py       # Plotly port of make_summary_plots
        │   ├── overlay.py       # FITS + cluster + beam overlay per epoch
        │   ├── compare_overlay.py # XVIII overlay on the shared CC/FITS image
        │   ├── synthesize_fits.py # single-epoch + stacked Stokes-I synthesis
        │   ├── uncertainty.py   # CC-derived 1σ position/PA error bars
        │   └── _extent.py       # initial zoom-box from cluster footprint
        ├── recommendations/
        │   ├── schema.py        # dataclasses for the JSON shape
        │   ├── store.py         # read/write/list reviewer JSON files
        │   ├── apply.py         # apply a Recommendation to a cluster_df
        │   ├── aggregate.py     # Stage-3 reconciliation (pure logic, tested)
        │   └── stage3_draft.py  # admin's in-progress Stage-3 picks (autosaved)
        ├── assets/              # Dash auto-loads .js/.css (resizable, keyboard, etc.)
        └── ui/
            ├── layout.py        # header + body + recommendations panel
            ├── callbacks.py     # source/model/view + selection + summary/overlay
            ├── numbering.py     # is feature-ID mode on? (drives the read-only lock)
            ├── urls.py          # rel(): prefix-aware in-app links (reverse proxy)
            ├── dashboard.py / dashboard_callbacks.py  # Assignment Dashboard page
            ├── compare.py / compare_callbacks.py      # /compare XVIII-vs-clustering page
            ├── nwin_panel.py / nwin_callbacks.py      # admin Window-N review
            ├── aggregation.py                          # Stage-3 aggregate panel body
            └── recommendations_panel.py / *_callbacks.py  # 4-tab bottom panel
```

`<prefix>` = `<source>.<emin>-<emax>` (e.g. `0003-066u.1994.00-2026.00`).
Source folder = `<source>_<emin>-<emax>` (underscore, not dot).

## Data schemas (worth memorizing)

### `merged_win_results.csv` (one row per epoch × clusterID)

Key columns: `source, band, ep_name, epoch (decimal yr), featureID, clusterID,
N_Icc, N_QUcc, avg_x, avg_y, dist, pa, core_x, core_y, fwhm_maj, fwhm_min,
iflux, qflux, uflux, pflux, evpa, select, robust, use_in_fit,
ClusterType, Nclusters, Nepochs, ep_min, ep_max, ref_epoch, origID,
medianFlux, centX, centY, slopeX, slopeY, accelX, accelY, sizeMaj, sizeMin,
sizePA, bmaj, bmin, bpa, inoise, pnoise`.

- `clusterID == -1` → unassigned CCs (one row per epoch; avg_x/y = NaN).
- `clusterID == 0` → core (typically). Don't plot PA for the core.
- `clusterID >= 1000` → special/synthetic; treat like unassigned (black `+`).
- `robust`, `use_in_fit`, `select` are Python booleans after read_csv.
- `featureID` → the **display** relabel of `clusterID` (added 2026-12; absent
  from older CSVs, from every `backups/` CSV, from the Window-N fits and from
  the XVIII table, so ALWAYS check before use). See **Feature IDs** below.
  **Never branch on it.**

### `merged_win_results.plotdata.npz` (numpy pickle, `allow_pickle=True`)

- `epoch_info` — structured array, one row per epoch: `(epoch_name, epoch_val,
  band, cc_file, fits_file, inoise, pnoise, sigma_cut, sigma_cut_area, bmaj,
  bmin, bpa, pix_to_mas)`.
- `cc_data` — structured array per clean component: `(epoch, x, y, stokes,
  flux, sizex, sizey, group, clusterID)`.
- `cc_labels` — int32 per-cc cluster labels (parallel to `cc_data`).
- `root_data_dir` — where FITS lived on the generating machine. The web app
  **ignores this** and fetches FITS from MOJAVE. `mojave-apply` overrides it
  when regenerating plots: passes `$MOJAVE_DATA` if set, else the baked-in
  value (`cli/apply._resolve_root_data_dir`).

### `source_run_param.csv` (one row per source; local data, gitignored)

NOT under `Results/` — a CSV next to the production data (found via
`data/source_params.find_source_params`: `results_dir` parent → `results_dir`
→ cwd **last**; `--source-params` / `source_params_file` override). App reads
only `Source` (band-less, e.g. `0003+380`, matched via
`split_source_band`) and `redshift` (float `z`, blank = unknown). Loaded once
into `{source: z}` (`load_redshifts`); blank/non-positive z → treated as z=0.
Drives host-frame Tb `(1+z)` and Kinematics `beta_app`.

### `astrometry_mojave.dat` (one line per source+astrometric epoch; local, gitignored)

NOT under `Results/` — a fixed-layout text file next to the production data,
found the same way as `source_run_param.csv` (`data/astrometry.find_astrometry_file`:
`results_dir` parent → `results_dir` → cwd **last**; `--astrometry-file` /
`astrometry_file` override). Holds
**absolute** RA/Dec of the core (cluster 0) with 1σ errors, for ~271 of our 487
sources and usually a minority of each one's epochs. Line layout (whitespace-split):

```
0003-066   20211023 h  4  EPOCH: 2021.81167  R: 00 06 13.89288712 -+ 0.0422     D: -06 23 35.3355558 -+ 0.0941  Corr: -0.0210  Obs: 151 / 157  Sca: 0 / 0
```

Join key is the **date** (`20211023` → our `ep_name` `2021_10_23`), NOT the
decimal epoch (which differs from ours in the last digits). Drives the
"Astrometric reference" option — see **Astrometric reference** below and
`docs/astrometric_reference.md`.

## MOJAVE FITS retrieval

URL pattern (from `grab_mojave_image` in `cluster_code.py`):

```
http://www.cv.nrao.edu/2cmVLBA/data/<source>/<epoch_name>/<source>.<band>.<epoch_name>.<stokes>cn.fits.gz
```

`<epoch_name>` = underscored form `1995_07_28`; `<stokes>` ∈ {i,q,u};
`<band>` = per-source code (`u` for U-band). Fetched on demand, cached under
`~/.mojave_review/cache/<source>/<epoch_name>/...` (`--cache-dir`).

## Web app: views and conventions

`build_summary_figure(view=...)` → a 2-row figure for four views, single-plot
for `Position Angle`:

| View | Top | Bottom |
|---|---|---|
| Position | distance vs epoch (+ polyfit), 1σ bars | centroid track (x,y) mas vs the reference position, +x reversed, equal scale (letterbox), 1σ bars, epoch-linked (below); −1 never drawn, core only when off-origin |
| Position Angle | *(single)* PA vs epoch, 1σ bars | — |
| Flux | I flux vs epoch (log y) | Tb vs epoch (log y; 15.4 GHz, z) |
| Polarization | P flux vs epoch (log y) | EVPA vs epoch |
| Kinematics | speed vs distance, 1σ bars, axes at 0 | X/Y velocity vectors w/ arrowheads, +x reversed |

1σ bars come from `plots/uncertainty.attach_position_uncertainties`
(`sig_dx/sig_dy/sig_dist/sig_pa`); see `docs/uncertainty_estimates.md`. The
**Visualize recommendations** checkbox defaults ON.

**Active-epoch marker.** The overlay's current epoch is drawn as a thin vertical
line on epoch-axis subplots so left/right panels stay linked while scrubbing.
`_epoch_label` publishes the decimal epoch to `dcc.Store(id="active-epoch")`; a
**clientside** callback sets `shapes` via `Plotly.relayout` (no trace rebuild →
cheap, preserves zoom). A per-view `epochAxes` map picks subplots: Position/PA →
`[x]`, Flux/Polarization → `[x, x2]`, Kinematics → none (resets shapes to `[]`).
Also keys on `summary-graph.figure` to re-apply after server rebuilds. Shapes
are exclusively this callback's.

**Epoch-linked XY panel (`assets/xy_epoch.js`).** The Position view's XY panel
has no epoch axis, so instead of the vertical line it gets two browser-side
behaviours, both `Plotly.restyle` on an already-drawn figure (never a server
rebuild — cheap enough to scrub epochs with, and `uirevision`/zoom and the
letterboxed domains survive):
- **Active-epoch squares** — the track points at the overlay's epoch get a cyan
  (`summary.XY_EPOCH_COLOR`) open square. An empty placeholder trace
  (`meta={"xy": "highlight"}`, last trace in `_draw_xy`) is filled in by the
  script; the epoch reaches it from the epoch-line clientside callbacks, which
  call `window.mojaveXY.setEpoch(<graph id>, epoch)`.
- **Epoch-range filter** — points outside the epoch range **visible in the
  distance-vs-epoch panel above** are hidden by nulling x/y, so zooming that
  panel in time thins a cluttered XY plot. No UI toggle and no opt-out: the top
  panel autoranges over every point when unzoomed, so it's a no-op until the
  reviewer zooms. Filters on **x (epoch) only** — a y (distance) zoom hides
  nothing — and XY axis ranges still span every point, so the frame is fixed
  and survivors don't move (reviewer decisions, 2026-08-05).

Every XY trace therefore carries `meta = {"xy": "track"|"overlay", "ep", "x0",
"y0"}` (`summary._xy_meta`): the drawn arrays are lossy once masked, so the
originals + epochs ride along in `meta`, which keeps the script **stateless**
(a rebuild ships fresh originals — no cache to invalidate). `"track"` traces
also seed the highlight; `"overlay"` (use-in-fit slash / selection halo) are
masked only. Applies to both main panes and both `/compare` Position panels
(`GRAPH_IDS`).

**No subplot/figure titles** (they duplicated axes + ate space). Instead
top-left badges:
- Summary: `build_summary_figure(source_label=)` draws the source name above
  each subplot, anchored to the **axis domain** (not paper) so it tracks the
  resizable divider. Kinematics vector panel folds its meaning into the bottom
  badge: `<source>,  X/Y Vector Plot`.
- Overlay: three-line badge — `<b>source</b>` / `epoch (val) · cbase` (+ mapping
  caveat) / provenance (`Clean Component Convolution` [`-Stacked · N epochs ·
  median beam`] or `FITS Image`, set as `image_source_label`). Anchored to
  `x/y domain`; top margin 52 to clear 3 lines.

**Resizable left-pane divider.** `assets/subplot_resize.js` floats a horizontal
grab bar over `#summary-graph`; drag re-balances the two subplots' `yaxis.domain`
via `Plotly.relayout`. Domains are independent of ranges, so zoom/legend survive.
Split fraction lives in a module var, re-applied on `plotly_afterplot` (guarded
against recursion). Default `0.50` reproduces `vertical_spacing=0.10`. Single-plot
views have no `yaxis2`; handle hides.

**View selectors (both panes are dropdowns in the panel title).** The left-pane
view selector is `dcc.Dropdown(id="view-picker")` sitting where the "Summary
plots" `<h4>` was (relocated from the header radios — same id + value strings, so
`_refresh_summary`, `_toggle_scale_row`, the click-selection callback and the
clientside active-epoch marker are all unchanged). Its five values are the
`build_summary_figure` views (labels = view names as-is).

**Right-pane mode selector.** A `dcc.Dropdown(id="right-pane-mode")` sits where
the "Epoch overlay" `<h4>` was, mirroring the left selector. `"overlay"`
(default) shows the per-epoch overlay exactly as before; any other value is a
`build_summary_figure` view string (same set as `view-picker`, plus the extra
`"overlay"` option) rendering a **second summary** in
`summary-graph-right` for side-by-side view comparison. `_toggle_right_pane`
flips `display` on `#overlay-mode-container` (wraps the epoch controls +
`overlay-graph`) vs `#summary-right-container` — so the epoch controls hide in
summary mode; the ◀/▶ buttons stay in the DOM (hidden), so `keyboard.js` is
untouched. Both summaries share `_build_summary_fig` (df resolution + error bars
+ selection highlight); distinct `uirevision` prefixes (`summary:` vs
`summary-right:`) keep their zoom independent. The right pane is **read-only for
selection** (highlights ride along via the resolved `select` column, but clicks
don't originate edits — the click-toggle is bound to `summary-graph`).
`_toggle_scale_row` shows the vector-scale slider when **either** pane is
Kinematics. `subplot_resize.js` stays bound to `#summary-graph` (no intra-pane
resize on the right).

**Zoom scope — `uirevision` keys (model is deliberately absent).**

| Graph | Key |
|---|---|
| left summary | `summary:<folder>:<view>:<summary-reset-counter>` |
| right summary | `summary-right:<folder>:<view>:<summary-reset-counter>` |
| epoch overlay | `overlay:<folder>:<overlay-reset-counter>` |

Scoped to (source, view) so zoom survives epoch scrubbing, selection clicks,
the visualize/astrometry toggles, pending edits — **and model switches**
(`current` ⇄ `backup_NNN` ⇄ `alt_model_<tag>` ⇄ `Rec:<slug>`), which is how a
reviewer compares models and only works at a fixed zoom. Every model under one
source covers the same source/epochs, so the axes mean the same thing; a source
or view change still flushes (different data domain / axis identities), as do
the ↺ Reset view buttons via their counters. Reviewer request 2026-11-02.
Trade-off: Plotly keys retained UI edits (legend hide/isolate included) by trace
INDEX, so a model whose cluster set differs can land a hidden-trace flag on a
different cluster — Reset view is the flush. The app already behaves this way
for every other data-changing input, which leave `uirevision` untouched.
`overlay_figure_for_epoch` passes the key into **every** `_empty_overlay`
placeholder (no plotdata / epoch out of range / FITS fetch failed) so a figure
with nothing to draw doesn't make Plotly discard the retained view either.

### Plotting conventions (spatial/sky plots) — also `docs/plot_conventions.md`

- **+x to the left** (astronomical). Use explicit `range=[hi, lo]`, not
  `autorange="reversed"`, so it composes with `scaleanchor` and so the letterbox
  (below) can read a concrete range.
- **Equal mas/pixel**: keep px/mas equal so a square in data is a square on
  screen and ellipses stay round at every zoom. Two mechanisms coexist:
  - **`scaleanchor`** (`scaleratio=1.0` + `constrain="domain"`) — used by the
    **Kinematics** vector panel. Equal scale, but drag-zoom is **locked to the
    panel aspect** (can't isolate a tall-skinny / wide-flat region). Reviewer
    accepted this there (2026-05-28) — **don't "fix" it by dropping
    `scaleanchor`** without the letterbox below.
  - **Letterbox** (`assets/equal_aspect.js`) — used by the **Position view's XY
    bottom panel**, the **epoch overlay** (reviewer-requested 2026-07-01), and
    the **admin Window-N overlay** (`nwin-overlay-graph`, same overlay figure).
    Those figures DROP `scaleanchor` (free-form / arbitrary-shape zoom) and the
    script re-imposes equal units by narrowing an axis *domain* so px/mas match
    the current ranges. Mode is chosen by `layout.meta` (titles can't
    disambiguate — Kinematics' bottom shares `X/Y [mas]` axes but keeps
    `scaleanchor`):
    - `meta == "xy-bottom"` (Position bottom subplot): **horizontal-only** —
      narrows `xaxis2.domain` only. `subplot_resize.js` owns the vertical split
      (`yaxis`/`yaxis2.domain`); disjoint props → no conflict. Equal units hold
      while the box has enough width; a wide-flat zoom may need a top/bottom
      divider nudge to stay equal.
    - `meta == "overlay-equal"` (overlay single panel — standard **and** admin
      Window-N overlay): **full-2D** — narrows whichever of `xaxis.domain` /
      `yaxis.domain` is roomier. Safe alongside the beam callback: that uses
      `Plotly.restyle` (no relayout event) and ignores domain-only relayouts
      (keys on `xaxis.range[*]`/`autorange`). `equal_aspect.js`'s `GRAPH_IDS`
      must list every such graph; `nwin-overlay-graph` renders inside a
      collapsed `<details>` so the wiring poll backs off to 1 Hz instead of
      giving up at 8 s. `wire` skips graph ids absent from the DOM (non-admin).
    Do NOT restore `scaleanchor` on the XY or overlay panels.
    - **Self-healing (why a stuck zoom can't survive):** the written domains are
      preserved by the figure's constant `uirevision` (for zoom persistence), so
      a bad domain would otherwise stick — and the modebar **home / double-click
      reset ranges but NOT domains** and don't bump `uirevision`, so they can't
      clear it. The script therefore recomputes on **both** `plotly_afterplot`
      AND `plotly_relayout` (the latter fires once with the *settled* ranges
      after any interaction, incl. a reset), rejects non-finite/transient inputs,
      and the re-entrancy guard is bulletproofed (try/catch + `finally` +
      watchdog) so it can never latch on. So the letterbox always re-converges
      and `uirevision` only ever preserves a *good* domain. Belt-and-braces: the
      **"Reset view"** buttons bump a counter folded into `uirevision`
      (`overlay-reset-counter`; `summary-reset-counter` for BOTH summary panes)
      → full axis re-init, the only one-click flush that also survives a stuck
      domain since it changes the key.
- Arrows: `fig.add_annotation(showarrow=True, arrowhead=2, ...)` — never
  line-mode + triangle-marker hacks.
- Always show black `×` at `(0,0)` (core); include `(0,0)` in auto-range.

### Overlay panel (FITS + cluster overlay per epoch)

`overlay_figure_for_epoch(bundle, epoch_int, cache_dir, source_no_band, band)`
→ `(figure, beam_params)`. Layers, bottom to top:

1. Contour of FITS Stokes-I. Levels at `cbase × 2ⁿ`, `cbase = 3.5 × inoise`.
   CLEAN image is already beam-convolved — **do NOT smooth before contouring**;
   `line.smoothing=1.0` (Bezier) is the most we add.
2. Clean components, colored by cluster (`cc_labels` mapped `origID →
   clusterID`; `origID` is the stable join key — `mojave-apply` rewrites
   `clusterID` but never `origID`, npz isn't regenerated). **Robust styling is
   per-CLUSTER**: `robust` can vary across a cluster's epochs; overlay collapses
   to the earliest-epoch value via `overlay.robust_by_cluster` (matches
   summary's `iloc[0]`) for CC scatter AND ellipses. Raw per-epoch flag made
   features flicker while scrubbing.
3. 3σ ellipse `2.548 × FWHM`, dotted, faint fill. Gated by `show_3sigma`
   (default False, no UI toggle).
4. FWHM ellipse: solid outline, faint fill. A **point-like** fit — size
   (`√(fwhm_maj·fwhm_min)`) 0 or `< POINT_SIZE_MAS` (0.05 mas) — draws a bold
   `+` (`symbol="cross"`) in the cluster colour instead (its ellipse would be
   invisible; XVIII Gaussian fits are occasionally exactly point-like).
5. Black cluster-number labels (skip core).
6. Black `×` at core.
7. Beam ellipse (lower-left) — **clientside callback** tracks the viewport on
   zoom/pan without a server round-trip (see gotchas).

**Contour source (header checkboxes)**, precedence order:
- **Stacked image** — overrides all. Every epoch's Stokes-I CCs shifted to that
  epoch's fitted core, accumulated on a common grid (median `pix_to_mas`),
  divided by epoch count, convolved once with the **median beam**. Built by
  `synthesize_fits.synthesize_stacked_stokes_i`, cached per `(source, model,
  csv_sha)`. Beam/`cbase` use medians. Cluster overlay still tracks the slider.
- **Use FITS images** — real CLEAN FITS for the epoch.
- default — synthesize the single epoch from its CCs + own beam
  (`synthesize_stokes_i`). Both synth paths share `_render_image`/`_beam_kernel`.

### Cluster styling (ported from cluster_code.py)

```python
cl_colors  = ["b", "g", "r", "m", "y", "gray"]    # cycle by clusterID
cl_markers = ["x","o","s","o","s","p","*","^","v","*","^","v","X","D","P","D","1"]
cl_fill    = ["none","full","none","none","full","none","full","none","full",
              "none","full","none","full","none","full","full","none"]
```

- Non-robust clusters → all slategray (`#708090`), keep marker/fill. In the
  legend (toggle/isolate by click). **Hide non-robust clusters** checkbox
  (`build_summary_figure(hide_non_robust=)`) drops them from plots + legend;
  unassigned (-1) counts as non-robust here, synthetic (`>=1000`) unaffected.
- `clusterID == -1` → black `+`, in legend. `>= 1000` → black `+`, never in
  legend. `_add_cluster_traces` gates legend on `cid == -1 or 0 <= cid < 1000`.
- `use_in_fit == False` → black slash overlay. `select == True` → gold
  open-diamond overlay.

### Numerical quirks ported from `make_summary_plots`

- **PA de-wrap**: `|pa[i]-pa[i-1]| > 300°` → nudge ±360°.
- **PA shift** (`shift_pa`): if median |pa| > 120° across non-core clusters, add
  360 to any PA < -60.
- **EVPA de-wrap**: period 180°, jump 150°.
- **Size floor**: `size = max(sqrt(fwhm_maj*fwhm_min), 0.1)` mas.
- **Tb**: `1.22e12 * flux * (1+z) / (15.4² * size²)` K (U-band). `z` per-source;
  known z → host-frame ("Tb host-frame [K]"), z=0 → observed ("Tb obs [K]").
- **Position polyfit / projected motion** (`_motion_fit`): every robust cluster
  with ≥5 valid `use_in_fit` points. Drawn for ALL such by default; the
  `≥3σ OR confidently-slow` test is recorded as `_MotionFit.significant`, not a
  gate. **Hide uncertain motions** checkbox (`only_3sigma=`) filters to
  significant. `_MotionFit.speed_err` drives Kinematics speed error bars.
  **Confidently-slow** = `speed + 3·speed_err < SLOW_SPEED_MAS_YR` (0.05): a
  stationary cluster has low SNR by construction, so the 3σ test alone would
  discard confident non-detections. `cluster_code.py` instead tested
  `speed < 0.05 AND sqrt(var_vx+var_vy) < 0.05` — an *absolute* error cut that
  also admitted marginal detections (0.042 ± 0.019 mas/yr = 2.2σ), so on slow
  sources the checkbox had nothing left to remove and looked broken
  (`2022+171u`: all three fits "significant", figure unchanged when ticked).
  Reviewer decision 2026-09-18; ~8% of fits sample-wide moved to hidden.

### Per-source redshift (`source_run_param.csv`)

`data/source_params.py` loads `{source: z}` once; `_refresh_summary` passes
`z = redshift_for(map, src.source) or 0.0` to `build_summary_figure(z=)`. Uses:
host-frame Tb `(1+z)`, and `beta_app = (1+z)·µ·D_A/c` on Kinematics hovers
(`source_params.beta_app`, astropy + flat ΛCDM H0=71 Ωm=0.27; omitted when z
unknown).

### Astrometric reference (header checkbox; `data/astrometry.py`)

Puts `(0,0)` at a point **fixed on the sky** — the source's MEAN absolute
astrometric core position — instead of at each epoch's own fitted core, on the
epochs that have an absolute position. `load_astrometry` builds
`{source: SourceAstrometry}` once; `_resolve_df_for_plot` calls
`apply_astrometric_reference(df, astrometry_for(...))` **last** (after recs — a
`change_clusterID` to 0 rewrites `core_x/core_y`, and the correction goes on top).

With `corr(e) = astro(e) − mean(astro)`:

```
reference = core(e) − corr(e)        # so plotted = avg − core + corr(e)
```

The **sign** is the trap: the origin is the mean, so a core displaced `+corr`
in absolute terms must plot at `+corr`. "core + correction" wobbles the core
backwards. Reviewer decision 2026-10-29.

- **Rewrites `core_x`/`core_y` and nothing else** — that's all it takes, since
  every consumer derives positions from `avg − core`: summary views, PA,
  motion fits, uncertainties, the overlay image/CCs/ellipses, synthesized +
  stacked contours, `compute_source_extent`. Adds `astro_sig_x`/`astro_sig_y`.
- `dx` is **+east** (= `+x`), `dy` +north. The file's RA offsets **and RA
  errors** are coordinate angles → multiply by `cos(dec)` (verified: at dec
  +81.6 the RA error column is ~6.5× the Dec one, ratio → ~1 once scaled).
  Corrections run ~0.1 mas rms, up to ~0.7 mas.
- **Mean over every epoch in the FILE**, not just the loaded model's — a
  source-level constant, so the frame never shifts when epochs change.
- **The core gets a real track** (was a flat zero line) and a real motion fit;
  its `sig_dist`/`sig_pa` stop being NaN. `_draw_xy` therefore draws cid 0 in
  the **XY panel** too — gated on `_has_xy_offset(s)` (`> 1e-6 mas`), i.e. on
  the DATA not the checkbox, so the plain core frame (and `/compare`) still
  hides it rather than piling a marker per epoch under the origin ×, and any
  future reference shift gets it for free. Uncovered epochs stay in the track
  at exactly (0,0) — there the reference *is* the core, and a gap would misjoin
  the dotted connector. Kinematics is deliberately NOT extended
  (`_draw_kinematics` keeps `mf.cid > 0`): core drift isn't feature motion, and
  a partially covered fit mixes real offsets with zero-offset epochs. Reviewer
  decisions 2026-10-29.
- **1σ bars** gain the astrometric error in quadrature as a third independent
  term, **only where finite** (`np.hypot` would propagate an uncovered epoch's
  NaN and wipe its bars). Reviewer decision 2026-10-29.
- **Stacked image** is rebuilt in the frame: `overlay.core_reference_key(df)` is
  part of the `_stacked_axes_for_bundle` lru_cache key AND is re-applied to the
  on-disk df inside it. Without that the contour background stayed core-aligned
  while the axes + CC overlay moved (it reloads the bundle from disk, so the
  caller's shifted df was invisible to it). Also fixes the same latent bug for a
  re-coring edit.
- **Coverage is partial and per-epoch**, so it's reported twice: the status span
  beside the checkbox (`(10 / 37 epochs)` — epochs that actually *join*;
  `(none for this source)` + disabled option where there's nothing to apply),
  and the overlay badge's 4th line (`Origin: astrometric (mean of N epochs) ·
  core offset +0.095, +0.044 mas` / `Origin: fitted core (no astrometry this
  epoch)`). Summary badge reads `<source>  ·  astrometric ref`.
- The black × at `(0,0)` is the **reference**, not necessarily the core:
  `build_summary_figure(origin_label=)` / `build_overlay_figure(origin_label=)`
  set its hover ("core" vs "reference", per epoch).
- **Deliberately NOT in `uirevision`** — ticking it keeps the zoom so the shift
  is visible in place.
- Scope: main review page (both summary panes + overlay). `/compare` stays
  core-referenced (XVIII has no astrometry → the panels would sit in different
  frames and break the shared extent); Window-N too (no `ep_name` to join —
  `apply_astrometric_reference` no-ops on such a frame by design).

### Feature IDs (header checkbox; `data/feature_ids.py`, `ui/numbering.py`)

`featureID` is the **display** numbering — the per-source relabel of
`clusterID` into the numbers a reader of the paper sees. It changes the text on
screen and NOTHING else.

- **Never branch on it, ever.** `clusterID` carries reserved values the code
  relies on (`0` core, `-1` unassigned, `999` park, `>=1000` synthetic) and the
  relabel does **not** preserve them: in production a park `999` becomes `362`
  and a synthetic `1000` becomes `203`, both indistinguishable from an ordinary
  feature (`0` / `-1` survive by luck of construction). So `_cluster_style`,
  the legend gate, `robust` collapse, eligibility, `customdata[0]`,
  `legendgroup`, the CC→cluster mapping and every byte of recommendation JSON
  stay on `clusterID`. Pinned by
  `tests/test_feature_ids.py::test_styling_and_customdata_stay_on_the_clusterid`.
- **Threading.** `cluster_labels_for(df, use_feature_ids)` → a `ClusterLabels`
  (`mapping` + `noun`), passed as `build_summary_figure(labels=)` /
  `build_overlay_figure(labels=)` / `overlay_figure_for_epoch(labels=)`. The
  default `CLUSTER_LABELS` is the identity labelling, and
  `cluster_labels_for` falls back to it whenever the column is missing — so a
  caller needs no branch and a backup silently renders clusterIDs. Sites: both
  summary panes' legend + hover, the Kinematics speed scatter, the overlay's
  black number + its hover.
- **Label format**: bare numbers; the mode is stated **once per figure** in the
  source badge (`0003-066u  ·  feature IDs`), not prefixed onto every label —
  and the symbol legend's heading follows the numbering
  (`ClusterLabels.legend_title` → `Cluster` / `Feature`), so a reader never
  sees "Feature 3" listed under "Cluster".
- **Legend order follows the displayed number** (`summary._rank_legend` +
  `ClusterLabels.sort_key`). Traces are built in clusterID order
  (`_build_slices` groups by it), so feature mode would otherwise list
  4, 2, 3, 200 for clusters 2, 3, 4, 13. Done with **`legendrank`**, not by
  reordering traces, so draw order (what overlaps what) is untouched; and
  applied in ONE pass over the finished figure keyed on `legendgroup`
  (`cid_<clusterID>`, which every helper already sets) rather than threaded
  through each trace builder — so a new view or helper can't fall out of step.
  Ranks are `1000 + position` (offset from plotly's default 1000, so an
  unranked trace keeps its place). Applied in **both** modes: in clusterID
  mode it reproduces the groupby order already there, so there's no branch.
  Relies on plotly.js sorting legend **groups** by the minimum `legendrank`
  in the group — every trace of one cluster carries the same rank, so the
  group minimum *is* that rank. A merged `"4+5"` sorts on its lowest feature;
  a non-numeric label sorts last rather than raising.
- **Default = feature IDs only when `source_phase == "final"`**
  (`feature_ids_default_on`). While a review is live the default stays
  clusterID — the numbering every recommendation is written in. NB all 483
  production sources are currently `final`, so feature IDs are the default
  sample-wide.
- **Feature-ID mode is READ-ONLY.** While feature numbers are on screen, both
  the reviewer `#recommendations-panel` AND the admin Stage-3 panel
  (`agg-controls-row` + `agg-panel-body`) are locked, and
  `_autosave` / `_do_submit` / `_autosave_agg_draft` / `_apply_aggregated`
  **refuse the write** — `pointerEvents:none` only stops a mouse. A reviewer
  ticks "Show cluster IDs" to edit. Reviewer decision 2026-12-07. The 📝
  dated-note box is deliberately NOT locked (prose into `notes/`, not a
  clusterID-keyed decision).
- **`ui/numbering.feature_ids_active(value, folder, model)` is the one
  predicate the locks key on** — and it checks the *displayed model* as well as
  the checkbox. The checkbox alone is wrong: a model with no `featureID`
  column renders cluster numbers whatever the box says, and locking the panel
  then is inexplicable. A `load_bundle` failure reads as "no feature IDs", i.e.
  editable, so an unrelated error can't lock the UI.
- **Toggle**: `dcc.Checklist(id="numbering-checkbox")`, header, value
  `"cluster"` = clusterID = editable. `_init_numbering` sets the per-source
  default and **disables** the option where the column is absent; it preserves
  the reviewer's pick across a **model** change (comparing models is why you
  switch) and re-applies the default on a **source** change.
  `_numbering_status` is separate because a property can't be both Input and
  Output of one callback.
- **A merged cluster names both features.** Visualizing a rec rewrites
  `clusterID` and leaves `featureID` alone, so one cluster can hold two
  features; `feature_label_map` labels it `"4+5"` rather than silently picking
  one — which also reads as the explanation of why two tracks became one. A
  cluster invented by a re-ID has no feature identity and falls back to its
  clusterID.
- **Scope**: the main review page only. `/compare` stays on clusterID (XVIII
  has no `featureID`, so the two panels would carry different numbering —
  same precedent as it staying core-referenced) and so does Window-N (the
  window fits have no such column). Both get it for free by not passing
  `labels`.

## Recommendations

Per-(source, model, reviewer) JSON at
`<recommendations-dir>/<source>/<model>/<reviewer-slug>.json`. The app NEVER
modifies `Results/`. A source whose Stage 3 is done is **closed** — see the
`final`-lock gotcha. Full schema in `recommendations/schema.py`:

```jsonc
{
  "source": "0003-066u", "model": "current",
  "model_sha": "<sha256 of the CSV reviewer saw>",
  "reviewer": "Reviewer Name", "updated_at": "2026-05-28T14:09:32+00:00",
  "source_comment": "...",
  "no_robustness_changes": false,   // sign off on robust flags as-is
  "cluster_feedback": {"3": {"recommended_robust": false, "comment": "..."}},
  "epoch_feedback": {"2003.10": {"comment": "..."}},
  "edits": [
    {"op": "change_clusterID", "scope": "single"|"all_epochs", ...},
    {"op": "set_use_in_fit",    "scope": "single"|"epoch",       ...}
  ]
}
```

- `recommended_robust`: `true`/`false`/`null` (no opinion). When ≠ the model's
  current flag, a `set_robust` edit is **derived** at render/apply time — NOT
  written into `edits[]`.
- `use_in_fit` scopes: `single`, `epoch`. `change_clusterID` scopes: `single`,
  `all_epochs` (multiple cids in one batch = merge).

### Source picker labels (`build_source_options`, `ui/layout.py`)

Option = `<source>   <reviewer-status>   [badge]`, plain strings (see the
`dcc.Dropdown` gotcha) with a `search` field = source name for type-to-filter.
Refreshed by `_refresh_source_badges`. Date range dropped (uniform). Status
(`_reviewer_status`, per reviewer): *needs review* (open + untouched), "review
in progress" (non-empty `current/` draft, no submission), **submitted** (bold).
Locked (`stage1`/`stage2`) and `final` get no note. Source-level **needs
discussion** flag (bold-orange) overrides all per-reviewer status. Badge
(`store.source_badge`): `[N]` / `[final]` / `[final − M]` / `[stage 1]` /
`[stage 2]`.

**Ordering.** Reviewers: their outstanding (unsubmitted) assignments first
(`★`-prefixed), then the rest, each group alphabetical. Admin
(`build_source_options(admin=True)`): triage queue — **needs discussion**
(`‼`) first, then **open + ≥2 submitted reviews** (`★`, ready to aggregate),
then **stage 1 / stage 2** (baseline work), then the remaining **open** sources
(needs review), then everything else (finalized), each group alphabetical.

### Panel layout (4 tabs)

`Robustness` (default) — `ID / use-in-fit Edits` — `Source Notes` — `Epoch
Notes`. Auto-saves on every field change.

| Tab | Contents |
|---|---|
| Robustness | "No changes suggested" checkbox + a row per *eligible* cluster (≥5 epochs `use_in_fit=True`) via `build_cluster_rows` (NOT a DataTable): clusterID, inline Robust/Non-robust radio **preloaded to current**, comment. Only a pick DIFFERING from current is recorded (row highlights soft-red). Core (0): radio disabled (always robust), comment editable. |
| ID / use-in-fit Edits | Selection-driven action panel (visible when summary points are selected) + pending-edits list (manual + derived `set_robust`). Manual edits get `[remove]`; derived are read-only, tagged "from Clusters tab". |
| Source Notes | One textarea, `source_comment`. |
| Epoch Notes | One `dcc.Textarea` per epoch (`build_epoch_rows`), NOT a DataTable cell. |

**Store-bridge pattern (both Robustness & Epoch Notes):** the DataTables were
replaced by real inputs because dropdown/edit popups rendered off-screen inside
the scroll panel. `cluster-feedback-table` / `epoch-feedback-table` are now
`dcc.Store`s mirroring the old `.data` shape, so consumers are unchanged.
`_sync_cluster_store` / `_sync_epoch_store` bridge inputs into the stores
(radios immediate on `value`; comments commit-on-blur on `n_blur`). `_do_submit`
reads the **live** input values directly (the bridge is a server round-trip the
submit microtask can't await). Radios preloaded to current → `build_rec_from_ui_
state` records an opinion only when a pick differs (else `None`), keeping
`is_empty()` / vote aggregation correct.

**The stores are triggers, never a data source (RESOLVED, do not regress).**
`_do_submit`, `_autosave` and `_resync_table_with_effective` all rebuild their
rows from the **live** components (`_cluster_rows_from_components` + the epoch
textareas); the stores stay as Inputs only so a radio click / blurred comment
still fires a save. Reason: Dash's ready-callback ordering (`getReadyCallbacks`)
blocks a callback only on pending **Input** edges — **State is never waited
on** — so a callback reading a store dispatches in the SAME batch as the bridge
that refills it and sees the *previous* source's rows (or nothing, on a fresh
page load). That silently lost robustness picks in production: `_load_for_source`
publishes the rendered rows and `edits-store` in one response, the resync fired
on `edits-store` with the stale store, rebuilt every radio at the model's
current status, and autosave wrote the wiped draft over
`current/<slug>.json` — the saved non-robust picks vanished while the comments
and edits survived. Wiring is pinned by `tests/test_rec_panel_state_sources.py`.

**Read-only modes:** `current` = editable/autosaves; `backup_NNN` /
`alt_model_<tag>` = locked, empty; `Rec: <slug>` = locked, shows that reviewer's
**submitted** JSON (drafts under `current/` stay private). Visual lock =
`opacity:0.7; pointer-events:none` on `#recommendations-panel`.

### Reset Recommendation dialog

Button beside Submit (current model only; `_submit_button_state`). 3-choice
modal (`#reset-rec-modal`): **Reset to last submitted** (loads
`submitted/<own-slug>.json` → `current/`; disabled when none), **Delete draft &
submitted** (`store.delete_recommendation` + `delete_submission`; empty rec is
never re-written so autosave won't recreate it), **Cancel**. Both actions bump
`rec-reset-counter` (Input on `_submit_button_state`) to re-evaluate Submit ⇄
Resubmit. Only touches the current reviewer's own files.

### Selection-driven edits

Summary points carry `customdata=[clusterID, epoch]`. **`_customdata` must
return plain Python lists, NOT numpy** — plotly.py 6 base64-encodes numpy as
typed arrays, so `customdata` reaches the browser as an object `{"0":cid,"1":ep}`
and `cd[0]` indexing silently fails. Cluster scatter uses SVG `go.Scatter` (not
`Scattergl`) for reliable click hit-testing + gold-halo overlay.

Two callbacks write `dcc.Store(id="selection-store")`: **clickData** toggles one
(cid, epoch) and **resets `clickData` to None** (else a repeat click no-ops);
**selectedData** (box/lasso) replaces contents. No-ops on Kinematics. Store
clears on source/model change. Highlight: set `cluster_df["select"]` per row from
the store; gold open-circle overlay renders the halo. **Open symbols use
`marker.color` as the outline** — transparent color erases it; use `"gold"` +
`go.Scatter`.

Action buttons (Edits tab) turn a selection into edits:

| Button | Edits |
|---|---|
| Mark use_in_fit=False on selected points | N × `set_use_in_fit / single` |
| Mark whole epoch use_in_fit=False | K × `set_use_in_fit / epoch` |
| Renumber selected points to ID X | N × `change_clusterID / single` |
| Renumber all epochs of selected clusters to ID X | M × `change_clusterID / all_epochs` (merge if >1 cid) |

Each click attaches the optional Comment to every generated edit; comment resets
after apply, selection persists.

### Visualize-recommendations + multi-reviewer

Header checkbox controls whether `recommendations/apply.py` mutates `cluster_df`
before summary + overlay build:

| Model | Checkbox | Plots show |
|---|---|---|
| *(any, on a reviewer-locked source)* | **disabled/off**, label says `(source closed)` | raw that-model data |
| `current` | off | raw current |
| `current` | on (the default) | current + user's in-progress UI recs |
| `backup_NNN` / `alt_model_<tag>` | disabled/off | raw that-model data |
| `Rec: <slug>` | forced on | current + that reviewer's JSON recs |

**The locked-source row wins over every other** (`_manage_visualize_checkbox`
keys on `source-picker` as well as `model-picker`; `--admin` is never locked).
A reviewer who can't *record* a recommendation mustn't be able to apply one
either — the only thing left to visualize is their own `current/` draft, which
is unfinishable, unsubmittable and on screen indistinguishable from the live
model. Reviewer decision 2026-12-08.

**The guard that matters is in `_resolve_df_for_plot`, not the checkbox.** A
loaded draft does NOT reach the figures from its file: `_load_for_source` fills
the panel's inputs/stores and `_resolve_df_for_plot` composes the pending rec
from that **live UI state** (`build_rec_from_ui_state`) — and the panel lock is
styling, so it doesn't stop the load. So the resolver re-tests
`recommendations_locked` and refuses, same split as the feature-ID lock. Pinned
by `tests/test_visualize_lock.py`, which drives the opinion through
`cluster-feedback-table` with `visualize-checkbox` forced to `["yes"]` exactly
as a stale client would.

Model dropdown (`_populate_models`): `current` + `backup_*` + `alt_model_*` + a
`Rec: <slug>` per **other-reviewer submitted** JSON (drafts never surfaced).

**Alt models (`alt_models/`)** ship their own `alt_model_<tag>_plotdata.npz`, so
the loader sets `npz_path` and the overlay renders the alt model's own CCs.
Otherwise treated exactly like backups (read-only) — every `model_key !=
"current"` gate already covers them; no alt-specific branching.

`<tag>` is **not** a number: the pipeline also writes descriptive ones
(`alt_model_recalcIDs_*`), possibly containing underscores. So
`loader.list_alt_models` discovers them **by file stem** — the stems of the
per-model `_config.json` and `_merged_win_results.csv` — instead of matching
`alt_model_(\d+)`, which silently dropped every named model (it never reached
the dropdown). The CSV is the indispensable file; a stem without it (a config
from an aborted run) is skipped. The stem **is** the model key, so it
namespaces itself; a stem that would collide with `current`/`backup_NNN` is
prefixed/dropped. Model keys are only ever compared against `"current"` and
`"rec:"`, so an arbitrary key needs no other change.

### Stage-3 aggregation panel (admin only)

Rendered only with `--admin`. Reconciles every reviewer's submitted rec for the
source into one model. Pure logic in `recommendations/aggregate.py` (tested);
body in `ui/aggregation.py`. See `docs/review_workflow.md` for the full stage
model.

- **Robustness decisions** — row per voted cluster, column per reviewer, single
  **Final** dropdown. Default = `default_final_robust` (majority of reviewer
  votes + current model as one equal vote; tie → current). Optional Reason.
- **Cross-ID / use-in-fit edits** — row per *unique* edit (dedupe excludes
  comments; proposers listed). **Accept** checkbox (default off) + Reason.
  **DISPLAY order ≠ APPLY order — they are two separate orderings, don't
  collapse them.**
  - *Display* (`aggregate.edit_display_key`, what the table shows):
    change_clusterID above set_use_in_fit, then **reviewer (alphabetical) →
    target ID (`to_id`) → current ID (`from_id`)**, then epoch, then key.
    Reviewer-major makes the table scannable as one block per reviewer (read
    against that reviewer's comments); target-before-current groups everything
    being folded INTO one cluster, which is the question being decided.
    `set_use_in_fit` rows have no from/to pair → reviewer → clusterID → epoch.
    A deduped row sorts under its **alphabetically first** proposer
    (`EditRow.proposers` is kept sorted for exactly that). `ui/aggregation.
    _edits_table` leads with **Proposed by** (the primary sort), prints the
    name only on the first row of each block, and rules the row above a new
    block. Reviewer request 2026-11-29.
  - *Apply* (`AggregationView.edit_apply_order`, published as the store
    payload's `edit_order`): **first-seen (submission) order**,
    change_clusterID before set_use_in_fit — unchanged from before the display
    sort existed. `apply.apply_recommendation_with_history` walks `rec.edits`
    **strictly in sequence** and change_clusterID edits **chain**: `36→24`
    then `24→1` means "fold 36 into 24, then all of that into 1", while the
    reverse order leaves a cluster 24 behind. Submission order keeps each
    reviewer's chain contiguous and in their intended sequence. Real case:
    `mll` on `2200+420u` proposes `51→37` AND `37→51` AND `51→62`. Pinned by
    `tests/test_aggregate.py::test_display_order_does_not_change_the_apply_
    order` + `test_the_reversed_chain_really_does_produce_a_different_model`.
    The ledger (`stage3_ledger_entry`) narrates
    `view.edit_rows_in_apply_order()` under the heading `Cross-ID /
    use-in-fit (in applied sequence):` — it records what the run DID, and a
    chain only reads correctly in the order it executed. Rejected rows are in
    no apply sequence, so they keep their first-seen position. The helper
    falls back to `edit_rows` when `edit_apply_order` is empty (hand-built
    view) rather than dropping edits from the one record that must be
    complete.
- **Reviewer comments** — read-only context.
- **Drafts — the panel's decisions autosave and survive everything.** Rows are
  rebuilt from scratch on source change / ↻ Reload / new submission, so the
  picks are persisted to `<recs>/<source>/stage3/draft_<admin-slug>.json`
  (`recommendations/stage3_draft.py`) and restored by `_build_agg_panel` →
  `build_aggregation_children(view, draft)`. Covers Final picks + reasons,
  Accept checkboxes + reasons, and the 📝 dated-note box; NOT the Preview
  checkbox. Dropdowns/checkboxes save immediately, free text on `n_blur`.
  Only picks DIFFERING from the computed default are stored — `store_payload()`
  publishes `rob_defaults` for exactly this — so opening a source leaves no
  file, and an empty draft deletes itself. One file per admin. Stale keys (a
  withdrawn vote, a re-keyed edit) are ignored on render; a data change never
  invalidates a draft. **Cleared only when the round concludes**: the in-app
  no-change finalize, and `mojave-apply --stage3-meta`
  (`cli/apply._apply_stage3_meta`) — the cut-n-paste path clears at the
  *commit*, not at command generation, so an admin who never runs it keeps
  their work. The 📝 box's draft also beats `pending_notes_seed`; **↻ Reseed
  from submissions** is the explicit way back to generated text. Reviewer
  request 2026-11-23. See `docs/review_workflow.md` § Stage-3 drafts.
- **Preview** — `_compose_agg` → one `Recommendation` (`compose_aggregated`);
  while **Preview aggregated** is ticked, published to
  `dcc.Store(id="agg-preview-rec")`, which `_resolve_df_for_plot` prefers over
  the reviewer's own Visualize on `current`. Store always present (None for
  non-admin).
- **Apply** — confirm modal forks on `Recommendation.is_empty()`:
  - **Has decisions** → **generates a copy-paste `mojave-apply` command** (NOT
    an in-app subprocess — that hit the `MOJAVE_CODE` env pitfall).
    `_apply_aggregated` writes `stage3/aggregated.json` + sidecar
    `aggregated.stage3.json` (`considered_slugs`, pre-rendered
    `stage3_ledger_entry` with `{{BACKUP_REF}}` placeholder + run N + **reviewer
    comments**, target `status`), then shows the command:
    `mojave-apply --recommendation …/aggregated.json --stage3-meta
    …/aggregated.stage3.json` (+ dirs, no `--no-confirm`). `mojave-apply
    --stage3-meta` (`cli/apply._apply_stage3_meta`) does the bookkeeping
    atomically: backup + regenerate `Results/` (PDF/MP4 opt-in via
    `--make-plots`; default SKIPS regen and MOVES prior plots into the backup),
    archive JSON → `applied/`, move `submitted/*.json` → `considered/<date>/`,
    append ledger (resolve `{{BACKUP_REF}}`), Status → `Stage 3 done · applied
    <date>`. Admin then clicks ↻ Reload.
  - **No decisions** → bookkeeping fully in-app (no `Results/` mutation):
    append `stage3_no_change_ledger_entry`, Status
    → `Stage 3 done · finalized (no changes) <date>`, archive `submitted/*.json`
    → `considered/<date>/`, bump `reload-counter`.
- **Needs Discussion** (`_mark_needs_discussion`) — flags for discussion without
  finalizing; source stays Stage 2 (`open`, nothing archived, `Results/`
  untouched). Adds `· needs discussion <date>` to Status (idempotent) +
  ledger entry. Detected by
  `store.source_needs_discussion`; `_reviewer_status` checks it before
  per-reviewer branches. Refuses unless phase is `open`. Cleared by a later
  Stage-3 apply.
- **Repeat applies (run N)** — everything **appends**: `stage3_ledger_entry
  (run_index=)`, `applied/<date>__aggregated[_n].json`, new backup,
  `considered/<date>/`. `final` + no open submissions → panel shows a
  waiting-for-next-round hint.
- **Dated note box** — textarea + "Add dated note to log" appends `### <date> —
  Note (by <admin>)` (`notes.dated_note_entry`). Seeded with pending reviewer
  comments (`notes.render.pending_notes_seed`, tagged `(reviewer)` with
  PARENTHESES — `[...]` would render as a markdown link). "Reseed from
  submissions" re-pulls. This box is a convenience, NOT the mechanism —
  comments are recorded automatically (below).

### Reviewer comments always reach notes/<source>.md

Applying archives `submitted/*.json` → `considered/<date>/`, after which nothing
in the app surfaces those comments — so **every** Stage-3 ending folds them into
its ledger entry via the shared `aggregate.reviewer_comments_block`:
apply-with-decisions, finalize-with-no-changes, and Needs Discussion. Until
2026-08-05 `stage3_ledger_entry` took no comments at all and the
apply-with-decisions path silently dropped them (the other two already folded
them in — hence the "inconsistent" symptom).

- Extraction + rendering: `notes.render.comment_entries` → `CommentEntry`
  (reviewer / where / text) with the canonical `.line` bullet. One place, so all
  paths and the audit tool agree.
- Scope: `submitted/` only — unsubmitted `current/` drafts stay private.
- Already-recorded comments are skipped (`unrecorded_entries`, via
  `unrecorded_notes_seed`), so a dated note the admin already pasted isn't
  duplicated. Matching is on the comment **prose**, not our bullet format (the
  Stage-2 section quotes it as `Cluster 3: …` prose, a dated note as
  `- (rv) cl 3: …`); short comments (< 12 non-space chars) additionally require
  their cluster/epoch identifier on the same line, since "OK" alone proves
  nothing. A **reworded** comment does not match and is reported/recorded again
  — preserving the reviewer's own words is the point.
- The apply-with-decisions entry is **pre-rendered into the sidecar** at
  command-generation time, so a submission arriving between generating and
  running the command isn't in it — the audit below catches that.

**Stage 2 is the other half.** The Stage-2 apply writes **no** ledger entry (the
ledger is Stage-3 only) and the Stage-2 prose is hand-written, so a builder who
skips "Seed from submission summary" leaves their own comments only in
`applied/<date>__<slug>.json`. That is how 46 comments went unrecorded in
production — every one the builder's own. **"Save & set Stage 2 done" now warns**
(`notes.audit.builder_comments_missing` → `#stage2-comment-warning`) listing the
builder's comments that aren't in the notes, with an **"Add them to Stage 2
notes"** button that appends them in the canonical bullet form. Non-blocking: the
save already happened. Reviewer decision 2026-08-05 — prompt at the deciding
moment, don't auto-write prose and don't add a Stage-2 ledger entry.

**Open ≠ lost.** A comment in a live `submitted/` rec is in flight: the notes
panel renders it under "Open suggestions (live)" and the Stage-3 ending will
record it. `SourceAudit` splits `missing` (archived → lost) from `open_only`
(in flight); the CLI lists only the former, summarizes the latter, and `--apply`
never writes an in-flight comment (Stage 3 will, alongside the decisions it
informed). Late submissions on a `final` source are just ordinary open work.

**Recovery** — `mojave-review-audit-notes` (`cli/audit_notes.py`, logic in
`notes/audit.py`) rebuilds the comment set from every submission on disk
(`submitted/`, `considered/<date>/`, Stage-2 `applied/<date>__<slug>.json`;
`__aggregated` skipped — those are the admin's own decision reasons) and reports
each ARCHIVED comment whose text is nowhere in the notes file (`--include-open`
adds the in-flight ones). `--apply` appends a dated "Recovered reviewer
comments" entry per source, with the origin as a **suffix** (prefixes would
break re-run recognition), so it's idempotent.

### Stage 2 vs Stage 3 apply — two distinct admin paths

Both use the cut-n-paste model (generate a `mojave-apply` command; the app never
shells out and never writes `Results/`):
- **Stage 2 baseline** — "Generate baseline apply command" (next to Stage-2
  notes editor) → `mojave-apply --recommendation <admin's own current/submitted
  JSON>`. `recommendations_callbacks_admin._do_generate`.
- **Stage 3 aggregated** — "Apply aggregated decisions" (🧩 panel) → the
  `--stage3-meta` command above.

Both populate the shared `apply-cmd-modal`. **Stage-gated visibility**
(`store.source_phase`): `stage1`/`stage2` → baseline button shows, 🧩 hidden;
`open`/`final` → baseline hidden, 🧩 shows (`_toggle_btn_visibility` /
`_toggle_agg_panel`). Stage-2 notes editor also has "Seed from submission
summary" (`format_submission_text` cleaned by `notebook_format.strip_for_notes`).

## Window-N review (admin — the `--editN` replacement)

Rendered only with `--admin`. Browses cached per-window fits and records per-window
N choices — no clustering runs in the app. The pipeline caches a fit for every
candidate N per window under `Results/<source>/cluster_fits/`.

- **Data** (`data/window_fits.py`): `list_window_fits` discovers files;
  `window_bundle(src, ref, N)` adapts one (window, N) fit into a `SourceBundle`
  so `overlay_figure_for_epoch` renders it unchanged (always synthesize).
  `bic_table` reproduces `BIC* = ln(Ndata)·k + complex·Ndata·⟨d²⟩/⟨Σbeam²⟩`;
  `complex` is the CURRENT model's value (`load_complex_factor`:
  `config_win.json` → `config.json`), NOT baked into window CSVs. BIC*-vs-N uses
  log y when all values positive. `build_window_meta` adds current N per window.
- **UI**: window/N/epoch sliders (epoch defaults to window ref epoch), BIC*-vs-N
  curve + N-per-window strip chart (click to jump), overlay for (window,N,epoch).
  N slider seeds: recorded choice > current N > BIC* suggestion.
- **Fixed zoom**: one source-wide box over every candidate cluster of every
  window × N (`window_fits.global_window_extent`, stored in
  `WindowMeta.extent`). `build_window_overlay` overrides per-(window,N) ranges +
  repositions beam. Constant uirevision
  (`nwin-overlay:<folder>:<reset-counter>`) → view never jumps; drag-zoom
  persists. **Reset view** (`nwin-reset` → `nwin-reset-counter` in uirevision)
  restores the box (needed: double-click autoranges and won't toggle back).
- **Keyboard** (while `#nwin-details` OPEN): `assets/keyboard.js` routes ←/→ →
  `nwin-win-prev/next`, ↑/↓ → `nwin-n-up/down`, `r` → `nwin-record-btn`
  (capture-phase + `stopImmediatePropagation`; skipped in text inputs). Panel
  closed → ←/→ step the main epoch overlay.
- **Resizable split**: `#nwin-split-handle` via the shared `assets/resizable.js`.
- **Choices** autosave to `<recs>/<source>/nwin_edits/nwin_choices.json` on
  every record/clear (deleted when last cleared; `model_sha` = merged CSV).
  Directory is stage-agnostic (N editing is offline Stage-2 work). No on-screen
  list — recorded N = red dots on the strip chart; per-window comment loads via
  `_nwin_load_comment`. Comment `dcc.Input` is `debounce=False` so
  type-then-record never saves a stale comment. Schema (what
  `find_clusters.py --N_win_file` consumes; bare int when no comment):
  ```jsonc
  { "source": "0003-066u", "model_sha": "<sha256>",
    "choices": { "1995.57-2000.03": 6,
                 "2001.83-2006.51": {"N": 4, "comment": "..."} } }
  ```
- **Hand-off**: "Generate rerun command" reads the **most recent
  `find_clusters.py` run string** (`window_fits.find_clusters_run_string`),
  strips `--editN`/`--show_results`/`--recalc_*`/old `--N_win_file`, appends
  `--recalc_IDs --N_win_file <abs nwin_choices.json>`. `--recalc_IDs` added
  unconditionally (N changes usually want full cross-window re-match; cheap with
  cached fits; user can delete). Run in the production working dir. Unmatched
  window labels are a hard error there — regenerate choices if windowing changed.
  **`run_string.txt` is not always a `find_clusters.py` command**:
  `src/update_cluster_df.py` (rebuilds the merged CSV from cached fits) writes
  its OWN command line there and copies the previous one to
  `backups/backup_NNN_run_string.txt`. Its flags are a different set, so
  stripping ours out of it drafts a command that can't run — the helper falls
  back through the backups newest-first (numeric order) to the last genuine
  `find_clusters.py` run and the drafted command notes which backup it came
  from. `src/rerun.py` has the same exposure (it `sys.exit`s on a non-
  `find_clusters.py` run string) — not fixed there.
- `cluster_fits/` is **excluded from server sync**
  (`server_sync/server_update_exclude.txt`) → panel is local-only; server deploy
  shows a hint. All ids prefixed `nwin-`; callbacks register only with `--admin`
  (`ui/nwin_callbacks.py`).

## Assignment Dashboard (`/dashboard`)

Second page (header link, `target="_blank"`), built by `ui/dashboard.py`; admin
actions in `ui/dashboard_callbacks.py` (registered unconditionally, bound to
admin-only components). Router in `app.py` on `pathname.endswith("/dashboard")`.

### Storage — `recommendations/_admin/assignments.json`

One JSON store (`data/assignments.py`), **under `recommendations/`** so the
normal sync carries it to the server (admin curates locally, syncs). Atomic
write + rotating snapshot to `_admin/backups/` (last 10). Schema versioned (v5);
`to_dict` emits full shape, `touch()` bumps version, so load→save upgrades.
Fields:
- `assignments: {reviewer_name: [AssignmentRecord]}` — keyed by full reviewer
  **name** (from `tokens.yaml` `name:`); must match deployed tokens.
- `source_target_dates: {source: "YYYY-MM-DD"}`. **"Save & set Stage 2 done"**
  (`_save_stage2`) auto-sets this to **today + 14 days** — opening a source for
  review gives reviewers a standard two-week window.
- `team_members: [name]` (v4) — manual roster (`prune_collision_reviewers`
  strips phantom `<base>_<N>`).
- `manual_reviews: {reviewer_name: [source]}` (v5) — explicit Stage-2 credit for
  sources advanced with no artifact. Counted completed, never in-progress.
- `paused_reviewers: [name]` — excluded from auto-balance, queue kept.

### Difficulty score (`data/difficulty.py`)

`score = N_epochs × mean(features_per_epoch)`, mapped to star cutoffs (★…★★★★★)
with ⚠ outlier flag. `balance_weight = sqrt(score)` compresses the tail; the
balancer schedules on `balance_weight`.

### Roster identity — names vs slugs (recurring gotcha)

Store keys on **names**; on-disk files key on **slugs** (`reviewer_slug(name)`).
Bridges translate explicitly. **Collision artifacts**: re-archived submission →
`considered/<date>/<slug>_2.json`; the `_N` suffix is folded to the base slug
everywhere identity comes from a filename (`all_submitting_reviewers`,
`all_review_submitters`, `reviewer_submitted_sources`,
`dashboard.known_reviewers`'s `_fold_collision_names`). Forgetting the fold mints
a phantom reviewer.

### Page anatomy

- Two stat-tile banners: **Team** (Total / Finalized / Ready for Completion /
  Ready for Review / Stage 1/2) and **My**. "Ready for Completion" = open with ≥
  `target` reviews **beyond the viewer's own** (viewer-relative); "Ready for
  Review" = open but short.
- **My queue** — assigned sources (admin: every Stage 1/2 source). Paginates 10.
- **Sample Status** — every source under a phase filter: Source / Rating /
  Reviews needed / Reviews (all-time) / Pending Reviews / Target. Paginates 10.
- **Reviewer summary** (admin) — expandable per-reviewer: current queue +
  lifetime **Completed** (≥ Submitted), off-queue drafts flagged `✎N`.

Source names are markdown deep-links to `<root>/?source=<name>`
(`_deeplink_source` selects the picker option). Picker lists a reviewer's
outstanding assignments first, `★`-prefixed (labels are plain strings — see
gotcha — so `★` stands in for bold).

### `assignment_status(recs, source, reviewer)`

`submitted` / `in_progress` / `pending`. **`submitted` = submitted at any time**
(open `submitted/` OR Stage-3 `considered/` OR Stage-2
`applied/<date>__<slug>.json`) — so a finalized review with a stale `current/`
draft reads as done. Only `pending` is eligible to move in a rebalance.

### Admin balancing actions (preview-then-apply; move PENDING only)

In `dashboard_callbacks.py`; each writes only `store.assignments`, navigates via
`url.href` (prefix-aware):
- **🔀 Auto-balance** — prune, then fill open slots (LPT on `balance_weight`);
  never moves existing work. **Prune (always on, shown in the preview)**:
  `plan_finalized_prune` + `apply_removals` drop every queue entry on a
  **finalized** source the reviewer never submitted — pending AND unsubmitted
  `current/` draft (the draft file itself is untouched), so nobody reviews a
  source whose Stage 3 is already applied. Submitted records stay (they credit
  completed work); so do sources credited via `manual_reviews`. Removals are
  re-planned from the fresh store on Apply, so a review submitted between
  preview and apply isn't pruned. Additions schedule on current load alone by
  default. **"Consider completed reviews"** checkbox (off by default) →
  `credit_prior_submissions` pre-seeds completed load (past contributors get a lighter share; first-round only).
  Admin excluded.
  **"Only unassigned sources"** checkbox → `auto_balance(only_sources=)`:
  fills slots only on open sources with no outstanding (non-`submitted`)
  assignment; full scored list still seeds load.
  **"Trim surplus assignments"** checkbox (off by default) →
  `plan_surplus_prune` → `SurplusPlan(removals, residual)`, applied via the
  same `apply_removals`. Gives BACK queue entries on open sources with more
  committed reviewers than `review_target`, where committed = submitted ∪
  outstanding — **the same definition the add side uses**, so the two halves
  can't fight. The add side always respected the target
  (`slots = review_target - len(committed)`), so a surplus never comes from
  over-assigning on purpose; it comes from assignments handed out *before*
  reviews landed, which nothing cleaned up. Rules: submitted is untouchable;
  **pending only — never an `in_progress` draft** (dropping the queue entry
  would orphan work the reviewer may not notice was abandoned, so a source
  with only drafts to spare just stays over target); donor is the reviewer
  with the **heaviest remaining weighted load** (outstanding-only, decremented
  as the plan is built), ties on name — alphabetical was rejected because on
  the real sample it emptied one reviewer's whole remaining queue by accident
  of name order. Sources processed heaviest-weight first. `residual` lists
  `(source, n_submitted, extra)` for sources still over target afterwards
  (over-reviewed by *submissions* alone — nothing to remove); the preview
  shows them so its arithmetic reconciles with the dashboard's Reviews
  column. Runs AFTER the finalized prune, against the post-prune store, and
  is re-planned from the fresh store on Apply like every other removal.
  Ignores "Only unassigned sources" (that scopes additions). Paused reviewers
  are deliberately NOT preferred donors — their queue is kept for their
  return. Reviewer decisions 2026-11-09; found 44 recoverable slots across 37
  of 87 open sources in production.
- **⚖ Top-up rebalance** — *move* pending to even out load. "Consider completed"
  checkbox → `rebalance_pending(base_load=)`.
- **🏖 Redistribute (break)** — spread one queue across the pool, optional cap +
  auto-pause.
- **↔ Move source**, **↪ Reassign queue**, **📅 Set target dates**, **👥 Manage
  team**, **✓ Credit my Stage-2 reviews**.

## XVIII Comparison page (`/compare`)

Read-only third page (header link on the review page, `target="_blank"`),
router in `app.py` on `pathname.endswith("/compare")`. Shows the old **MOJAVE
Paper XVIII** Gaussian fits (left) beside the current **clustering** fits
(right). Two panels, each a right-pane clone: a mode dropdown (Position /
Position Angle / Flux / Kinematics / Epoch overlay — **no Polarization**, XVIII
has none). Panel id prefixes `cmp-x` (XVIII) / `cmp-c` (clustering). Callbacks
registered unconditionally in `ui/compare_callbacks.py` (built per-prefix in a
loop; inert off-page).

- **Shared epoch axis.** ONE stepper (`cmp-epoch-slider` + ◀/▶ above both
  panels) drives both sides so they always show the same epoch. The master
  list is the **union** of both sides' epochs (`_master_epochs`; clustering
  names win); a side missing the selected epoch renders a **blank map**
  (clustering is the superset, so blanks fall on the XVIII side past ~2013).
  The blank map carries the panel's **overlay `uirevision`** (`_blank` /
  `_empty_overlay` both take one) so stepping THROUGH a blank epoch doesn't make
  Plotly discard the retained zoom — a locked, zoomed view survives across
  epochs instead of resetting when a side goes blank.
  `cmp-active-epoch` publishes the decimal year → a per-panel **clientside
  vertical marker** (`_MARKER_JS`) on the summary epoch-axis views (Position /
  PA / Flux; none on Kinematics/overlay), mirroring the main page's marker.
- **Shared XY extent.** `_shared_extent` = union of both sides' cluster
  footprints, passed as `extent`/`extent_override` to both overlays (new param
  on `overlay_figure_for_epoch` / `build_overlay_figure` / `build_xviii_overlay`)
  so both panels frame identically. Per-panel `Reset view` stays independent.
- **Shared Kinematics vector scale + frame.** Both panels draw velocity arrows
  at ONE absolute scale AND frame the X/Y vector panel to ONE shared box, so
  equal speeds read as equal-length vectors on both sides — always, independent
  of the display-lock (per-panel auto-scale + auto-frame were confusing). Scale:
  `_summary` computes it over BOTH sides' fits via
  `summary.kinematics_vector_stats` + `shared_vector_scale_abs`, passed as
  `build_summary_figure(vector_scale_abs=)`. Frame: `_shared_extent(source)`
  passed as `build_summary_figure(kin_extent=)` → explicit reversed x / y range
  on the vector subplot (keeps scaleanchor + constrain="domain"; the letterbox
  is inert for Kinematics — no `meta`). Both None (either side lacking a fit)
  → each panel auto-scales/autoranges as before (also the main page's default).
  Per-panel vector-scale slider still multiplies ON TOP (both default 1.0).
- **Shared display controls** (`controls_bar`, above both panels — NOT per-panel):
  - `cmp-use-fits` — one FITS toggle drives BOTH overlays.
  - `cmp-lock-axes` — mirror zoom/pan between the two panels so they always show
    the same plotting area. Clientside `_SYNC_JS` (per source→target graph;
    overlay↔overlay + summary↔summary). **It reads the SOURCE graph's live
    `_fullLayout` axis ranges — NOT `relayoutData`** — because the overlay's
    equal-aspect letterbox (`equal_aspect.js`) fires a domain-only
    `Plotly.relayout` right after a zoom and Dash keeps only the LATEST
    relayout event, so a payload-based range filter sees nothing (this was the
    "lock doesn't work on overlays" bug). Only ranges are copied (domains left
    alone → each panel keeps its own letterbox). A global `window.__cmpAxisSync`
    guard (400 ms) + a per-axis near-equal check break the echo loop (the
    target's own relayout and the letterbox's follow-up domain event).
    `_SYNC_ENABLE_JS` mirrors left→right on toggle-on. Dummy `cmp-sync-*` stores
    are the outputs.
- **Contour base is 3σ everywhere.** `cbase_factor` defaults to **3.0**
  (`cbase = 3.0 × inoise`) in `build_overlay_figure` /
  `overlay_figure_for_epoch` / `build_xviii_overlay` — used by the main page and
  both compare panels. (Was 3.5; a per-page 3× toggle was tried and dropped as
  needless — 3.0 is close enough and now universal.)
- **Source list** (`compare.compare_source_options`): XVIII sources ∩ current
  Results ∩ **phase == `final`** (`store.source_phase`). One shared
  `cmp-source-picker` drives both panels.
- **XVIII → our schema** (`data/xviii.py`, `build_xviii_cluster_df`): parses the
  bundled MRT (`data/MOJAVE_XVIII_apjac230ft4_mrt.txt`, `--xviii-table`
  overrides) into the *exact* cluster_df columns `build_summary_figure` reads.
  `F`→`clusterID` (0=core), `I`/1000→`iflux`, `r,PA`→`avg_x/avg_y`
  (`x=r·sinPA, y=r·cosPA`), `MajAxis`→`fwhm_maj`, `MajAxis·Ratio`→`fwhm_min`,
  `MajPA`→`cpa/sizePA`, `f_F=='a'`→`use_in_fit=False`, `Robust?`→`robust`
  (per-feature, earliest non-blank). **Registration (MRT Note 3):** the core
  feature's `r,PA` is from the **map center** (= our `core_x/core_y`), non-core
  from the **core**. So `avg_x/avg_y` hold absolute map positions
  `X0 = (r0·sinPA0, r0·cosPA0)` for the core and `X0 + (rk·sinPAk, rk·cosPAk)`
  for feature k; `core_x/core_y = X0` (the *summary* frame — `avg−core` = the
  pure XVIII core-relative offset, core at 0). Each epoch is snapped to the
  nearest MOJAVE observation in the npz (shared background image). `pflux/evpa
  = NaN`.
- **XVIII overlay** (`plots/compare_overlay.build_xviii_overlay`): reuses
  `overlay.build_overlay_figure` with `cc_labels=None` — background = our clean
  components synthesized (default) or real FITS (`Use FITS` checkbox), our CCs
  drawn as faint grey context dots, **ellipses/labels from the XVIII df**. It
  **re-registers** by overriding the df's `core_x/core_y` with the fitted
  clustering core, so the Gaussians sit on the clustering-core-centered image
  at their true `X0−core` offset (the small XVIII-vs-clustering core-fit
  registration difference is preserved, not zeroed). The clustering side just
  calls `overlay.overlay_figure_for_epoch` unchanged. Both
  overlay graphs (`cmp-x-overlay-graph`, `cmp-c-overlay-graph`) are added to
  `equal_aspect.js` `GRAPH_IDS` and get the beam-reposition clientside callback
  (`_BEAM_JS` templated per graph id).

### Reverse-proxy path prefix

`--url-base-prefix /mojave-review/` (or `MOJAVE_REVIEW_URL_BASE_PREFIX`) makes
Dash serve under the prefix; every in-app link routes through `ui/urls.py`
`rel()` (= `dash.get_relative_path`, no-op at root). **Proxy must preserve the
prefix** (`proxy_pass …:<port>;` NO trailing slash). Root-path hosting needs
none. See `docs/deployment_phase2.md`.

## Multi-project (several review efforts, one process)

`projects.py`. A *project* is one directory holding `Results/` (and
conventionally `recommendations/`; `notes/` is derived as its sibling, and the
data tables are discovered because the project root **is**
`results_dir.parent`). Declared by `--project <name>=<path>` (repeatable),
`--projects-dir <dir>`, or a `projects:` block in `config.yaml`; the CLI
flattens its own into the config layer so CLI > env > yaml holds. Names become
URL segments — validated as such, derived from the basename when omitted
(`MOJAVE_1996.00-2026.00` → `mojave`), a **symlink's name beating its
target's**, and refused when they'd shadow `dashboard`/`compare`/`assets`/
`static`.

`build_dispatcher` makes one Dash app per project at `<mount-root>/<name>/`
with `proxy_strips_prefix=True` (a `DispatcherMiddleware` strips the mount
segment exactly as a stripping proxy does), and redirects **every** unmatched
path into the default (first) project preserving path + query — so `/`,
`/dashboard` and `/?token=…` all keep working. Declaring no projects skips the
dispatcher and mounts one app at the root, byte-identical to before.

**Per project:** `Results/`, `recommendations/`, `notes/`, the data tables.
**Shared:** FITS cache (keyed by MOJAVE data identity, so project-independent)
and `tokens.yaml` — one token per reviewer, by reviewer request. That shared
token is why `build_dispatcher` passes the **mount root** as
`cookie_scope_prefix`: the cookie is `("mr_token", "/")`, so one login covers
every project. Per-project scoping would 403 a reviewer clicking into their
second project.

**Switcher:** `ui.layout.build_project_switcher(project_nav, current_project)`
→ a `<details>` of plain links to sibling mounts (current marked `●`), or
**None** below two projects. Links not a `dcc.Dropdown`, so switching needs no
callback and each project keeps its own URL/Back behaviour. `project_nav` is
`[(name, label, href)]` — plain data, so `ui` never imports `projects`.

**Bad project declarations:** `wsgi.py` uses `resolve_projects_tolerant` — an
unusable project (data not synced, path typo, moved mid-migration) is skipped
and logged at ERROR, and the rest are served; it fails only when NOTHING is
usable. The CLI keeps strict `resolve_projects` (the operator is reading the
error). Aborting everywhere was the original behaviour and it black-holed
MOJAVE's reviewers on the first deploy because BK224 wasn't synced yet.

**Logging:** `_logging._ProjectContextFilter` tags each record with the project
handling the request (`[bk224] …`), resolved per record from the Flask app in
context (`create_app` stashes the name under `PROJECT_NAME_KEY`). Attached to
the **handlers** — a logger's filters don't see records that merely propagate
up from children. Single-project output is byte-identical (empty tag);
`build_dispatcher` logs the mount table at startup, since that happens outside
any request.

Rationale and the full history are in `docs/multi_project.md`.

## Running the web app

```bash
cd mojave_review && pip install -e .          # one-time
mojave-review --results-dir ../Results        # http://127.0.0.1:8050
```

Flags: `--reviewer "Name"`, `--port`, `--no-browser`, `--cache-dir`,
`--recommendations-dir`, `--admin` (Dashboard balancing + Stage-3), `--url-base-
prefix /mojave-review/`, `--astrometry-file` (absolute-astrometry table;
auto-discovered otherwise). For Drive data: use Google Drive for Desktop and point
`--results-dir` at the local mirror.

## Phase plan

1. **Phase 1** — pip-installable local app. ✓ viewer, overlay, recommendations.
   Keyboard-key parity (`n/b/i/a/u/r`) is the remaining optional polish.
2. **Phase 2** — host on the university server with per-user static tokens
   (~6 reviewers) from `tokens.yaml` (cookie / `?token=…`), per-user recs dirs.
   Full plan + IT/hosting requirements in `docs/deployment_phase2.md`. Google
   OAuth evaluated and rejected as overkill.

## Don't / gotchas

- **`robust` is a per-CLUSTER property** — keep it uniform across a cluster's
  epochs. A per-epoch-inconsistent flag is a latent bug (overlay flicker).
  `apply.apply_recommendation` enforces this (`_normalize_robust_per_cluster`,
  canonical = earliest-epoch, **core forced True**). Viewer collapses strays too
  (summary `iloc[0]`, `overlay.robust_by_cluster`). Legacy CSVs: read-only ⚠
  banner (`_robust_warning`); repair with `mojave-review-audit-robust
  --results-dir … [--apply]` (CSV-only, backs up + logs to `history.txt`).
- **`robust=True` on an INELIGIBLE cluster is the second defect class** (< 5
  `use_in_fit=True` epochs). Detected by `apply.robust_ineligible` (cid → n_fit;
  scope `0 < cid < 1000`, so the park ID 999 **is** included — it renders as an
  ordinary coloured cluster — while core / −1 / synthetic are not), repaired by
  `_normalize_robust_eligibility`; both the audit CLI and the ⚠ banner report it
  alongside the inconsistency class. The eligibility rule itself is **not** new
  (`_apply_auto_eligibility`: "ineligibility is hard") — but it only reconsiders
  clusters an *edit* touched, so a cluster born that way in the pipeline was
  never re-checked, and the Robustness tab lists eligible clusters only, so no
  reviewer could flag it either. Three in the sample (found 2026-10-07):
  `0306+102u` cl 9, `1127-145u` cl 9, `0415+379u` cl 999. Deliberately NOT
  folded into `apply_recommendation` — that must not rewrite untouched clusters
  (and the no-op fast path must survive); sample-wide repair is the CLI's job.
  The reverse (eligible + non-robust) is normal reviewer judgement, not a defect.
- **A parked row must not inherit a robust flag.** `_apply_auto_eligibility`
  used to skip `PARK_ID` entirely, so a row displaced by the 999-overlap rule
  arrived carrying the robust flag of the cluster it came from (that's
  `0415+379u` cl 999: the 2017.46 core row, 0 fitted epochs, robust=True). It
  now demotes 999 unconditionally, and still never promotes it.
- **`source_run_param.csv` / `astrometry_mojave.dat` are per-PROJECT, and cwd
  is the LAST discovery slot** (`results_dir` parent → `results_dir` → cwd),
  pinnable via `source_params_file` / `astrometry_file` (config) or
  `--source-params` / `--astrometry-file`. cwd used to be searched *first*,
  which silently applied whichever directory the app started in; with one
  process serving several projects that would give project B project A's
  redshifts, failing only as wrong Tb / missing `beta_app`. An explicit path is
  returned **even when the file is missing**, so a typo reads as "no
  redshifts" against the named path instead of falling back to a stray file.
- **The auth cookie is scoped per app** —
  `auth.middleware.cookie_identity(url_base_prefix)` → `(name, path)`.
  Root-mounted keeps the historical `("mr_token", "/")` so an upgrade logs
  nobody out; a prefix gives `("mr_token_<slug>", "<prefix>")`. Both halves
  matter: the *path* stops the browser sending project A's cookie to B, the
  *name* keeps a stray cookie diagnosable and covers a root-mounted app
  (whose `path="/"` matches everything) plus nested prefixes (`/review/` is a
  path-prefix of `/review/bk224/`). Without this, two apps on one host
  overwrite each other's token and a reviewer 403s on returning to the first
  — reproduced and fixed against two live servers sharing one cookie jar.
- **`ui.urls.rel()` must not use `dash.get_relative_path`.** That reads
  `dash._get_paths.CONFIG`, a process-wide singleton every `Dash(...)`
  constructor overwrites, so with one app per project the LAST app built wins
  and every project's links point at it (observed: MOJAVE's header linking to
  `/bk224/dashboard`). Dash's own asset/callback URLs come from each app's own
  config and are fine, which is what makes it easy to miss — the page loads and
  only navigation is wrong. `rel()` reads the prefix from the Flask app serving
  the current request (`create_app` stashes it in `server.config`).
- **`featureID` is a label, never a key.** It does not preserve `clusterID`'s
  reserved values (park `999` → `362`, synthetic `1000` → `203`), so anything
  that branches on a cluster's id — styling, legend gating, robust/eligibility,
  `customdata[0]`, `legendgroup`, CC→cluster mapping, every edit and vote — must
  see the `clusterID`. The relabel reaches exactly the text drawn on screen,
  via `ClusterLabels`. See **Feature IDs** above.
- **The feature-ID lock must be checked SERVER-SIDE too.** The panel styling
  (`opacity` + `pointerEvents:none`) is cosmetic; `_autosave`, `_do_submit`,
  `_autosave_agg_draft` and `_apply_aggregated` each re-test
  `feature_ids_active(...)` and refuse, so a stale client or a hand-rolled POST
  can't persist a decision composed against feature numbers.
- **Don't write back into `Results/`.** Recommendations are the only output.
- **`grab_mojave_image` opens local files, not URLs.** The web app has its own
  fetcher; don't reuse that function.
- **`.plotdata.npz` uses `allow_pickle=True`.** CSV is the authoritative
  cluster-level table; npz is needed only for the FITS overlay.
- **`_stacked_axes_for_bundle` re-reads the bundle from DISK** — the caller's
  patched `cluster_df` (shim bundle) is invisible to it, so anything that moves
  `core_x`/`core_y` must also ride in its cache key. It takes
  `overlay.core_reference_key(df)` for exactly that and re-applies those cores
  inside. Add a new per-epoch input to the stack the same way, or the contour
  background silently renders in a different frame from the overlay on it.
- **A backup CSV has no matching npz** → loader returns `plotdata=None`; overlay
  must handle it gracefully.
- **`autorange="reversed"` + explicit `range=[hi, lo]` fight.** Use explicit
  reversed ranges so `scaleanchor` composes.
- **Don't smooth the FITS image before contouring** (already beam-convolved).
  Use `line.smoothing` on the contour if needed.
- **Clientside callbacks that "patch" a figure must call `Plotly.restyle/
  relayout` directly and return `no_update`**, not a modified figure — returning
  a figure resets `uirevision` zoom. (Beam + active-epoch callbacks do this.)
- **`gd.data[i].x` is NOT what's drawn — read `gd._fullData[i].x`.** plotly 6
  ships numeric arrays base64-encoded (`{dtype, bdata}`) and leaves them encoded
  in `gd.data`, decoding only into `_fullData` (nulls → `NaN`, so treat null and
  NaN alike). `xy_epoch.js` compared against `gd.data` at first and every trace
  looked changed after each rebuild → a full pointless restyle of the panel.
- **A skipped clientside pass must be REMEMBERED, not dropped.** Scripts that
  guard against re-entering on their own `Plotly.*` call (`xy_epoch.js`,
  `equal_aspect.js`) will swallow a real zoom/epoch change that lands inside
  that window, and nothing re-fires afterwards → stale render until the next
  interaction. Set a `pending` flag and re-run on release (`xy_epoch.release`);
  it converges because a pass with nothing to change issues no call.
- **Dash `assets_folder` defaults to `./assets` relative to CWD** — `app.py`
  sets it to the package dir so `pip install` ships the JS/CSS.
- **`*-open` markers use `marker.color` as the outline** — transparent color
  erases them. Use a real color + SVG `go.Scatter` (not `Scattergl`) for
  thin-outline overlays.
- **`clickData` doesn't change between identical clicks** → callbacks no-op.
  The click-toggle callback outputs `clickData=None` at the end; guard the
  re-fire with `if not click_data: return no_update`.
- **`allow_duplicate=True` callbacks get hashed output keys** — curl smoke tests
  need the hash (from `app.callback_map`); browsers route automatically.
- **Recommendations against non-`current` models are not permitted** (backups /
  other-reviewer views are read-only; panel locks, autosave skips).
- **A `final` source is LOCKED for reviewers, like `stage1`/`stage2`**
  (`store.LOCKED_PHASES`; `--admin` bypasses). Stage 3 applied = closed, and
  reopening is the admin's call. Enforced server-side in `_do_submit` AND
  `_autosave` — not even a private draft — with the Submit/Reset buttons hidden
  and `store.lock_reason` shown inside the dimmed panel (a greyed panel with no
  reason reads as a bug). Unenforced until 2026-12-08, by which point 49
  submissions had piled up on 42 finalized sources, none of which any Stage-3
  round could see (applying archives that round's `submitted/` into
  `considered/`). They were retired to `<source>/late_submissions/` — a folder
  NOTHING reads, deliberately not folded into `notes/` (a suggestion nobody
  acted on confuses the decision record). NB 483 of 485 sources are `final`,
  so the review page is now effectively read-only for reviewers sample-wide.
  The same predicate also disables **Visualize recommendations** (see that
  section) — otherwise a reviewer could still render a stale `current/` draft
  they can no longer edit.
- **`dcc.Dropdown` option labels must be `string | number`, never a component.**
  A component emits a dict → **React error #31**, which Dash's error boundary
  catches by **blanking the surrounding render pass** (so an unrelated panel
  silently shows nothing). Convey status in label text + use the `search` field.
- **Multi-output callbacks need `allow_duplicate=True` on EVERY duplicated
  output.** Missing one passes server registration but the browser rejects it
  with "Duplicate callback outputs", killing the ENTIRE client callback graph
  for that mode — invisible to curl/`test_client` (they bypass the client
  graph).
- **Readers of `submitted/` fire off `submit-trigger`** alongside `_do_submit`
  (which writes it) with no ordering guarantee — a reader can miss the user's
  own just-submitted rec until the next ↻ Reload. A post-write signal store was
  tried and reverted; if re-attempting, verify it doesn't break the admin
  callback graph.
- **Overlay epoch-stepping (RESOLVED, do not regress):** `assets/keyboard.js`
  must listen in the **capture phase** and `stopImmediatePropagation()` before
  clicking `#epoch-prev/next` — otherwise a keypress with the `dcc.Slider`
  handle focused fires BOTH the slider's native step AND the button (+2 epochs;
  self-heals after a button click moves focus off the handle). **Do NOT add
  `uid`s to the contour trace** — a `uid` + plotly 6's base64 `z` makes
  `Plotly.react` skip the contour redraw, freezing the image. (Both were real
  bugs; the `uid` attempt was a reverted dead end.)

## Useful local commands

```bash
# Audit (and repair) bad robust flags in saved CSVs: inconsistent across a
# cluster's epochs, OR robust on a cluster with < 5 use_in_fit=True epochs
mojave-review-audit-robust --results-dir ./Results [--apply]

# Reviewer comments missing from notes/<source>.md (lost by pre-2026-08-05
# Stage-3 applies); --apply appends a dated recovery entry. Safe to re-run.
# Open submissions are in flight, not lost: summarized only (--include-open
# to list them), and never written by --apply.
mojave-review-audit-notes --recommendations-dir ./recommendations \
    [--include-open] [--apply]

# Per-source difficulty scores + star distribution
mojave-review-difficulty --results-dir ./Results

# Smoke test the loader + figure
python3 -c "
from pathlib import Path
from mojave_review.data.loader import list_sources, load_bundle
from mojave_review.plots.summary import build_summary_figure
b = load_bundle(str(list_sources(Path('Results'))[0].folder), 'current')
print(len(build_summary_figure(b.cluster_df, view='Position').data), 'traces')
"

# Hit a Dash callback without a browser
curl -fsS -X POST http://127.0.0.1:8050/_dash-update-component \
  -H 'Content-Type: application/json' \
  -d '{"output":"summary-graph.figure",
       "outputs":{"id":"summary-graph","property":"figure"},
       "inputs":[
         {"id":"source-picker","property":"value","value":"<absolute folder path>"},
         {"id":"model-picker","property":"value","value":"current"},
         {"id":"view-picker","property":"value","value":"Position"},
         {"id":"vector-scale","property":"value","value":1.0}
       ],
       "changedPropIds":["view-picker.value"]}'
```
