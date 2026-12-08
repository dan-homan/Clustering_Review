"""Feature IDs — the *display* numbering for clusters.

The pipeline now writes a ``featureID`` column into
``<prefix>.merged_win_results.csv``: a per-source relabelling of ``clusterID``
into the numbers a reader of the paper will see. It is **display only**. Every
identity decision in this app — styling, legend gating, robustness
eligibility, selection, and above all the recommendation / edit JSON — stays
keyed on ``clusterID``.

That separation is not stylistic. ``clusterID`` carries reserved values the
code relies on (``0`` core, ``-1`` unassigned, ``999`` park, ``>=1000``
synthetic) and the relabelling does NOT preserve them: in production a park
``999`` becomes ``362`` and a synthetic ``1000`` becomes ``203``, both
indistinguishable from an ordinary feature. Only ``0`` and ``-1`` survive by
construction. So anything that branches on a cluster's id must never see a
featureID.

The column is absent from older CSVs (and from every backup, from the
Window-N fits, and from the Paper XVIII table), so presence is always checked,
never assumed — ``cluster_labels_for`` degrades to the plain ``clusterID``
labelling on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import pandas as pd


FEATURE_ID_COL = "featureID"


def has_feature_ids(df: pd.DataFrame | None) -> bool:
    """True when this model's table carries usable feature IDs."""
    if df is None or FEATURE_ID_COL not in getattr(df, "columns", []):
        return False
    return bool(df[FEATURE_ID_COL].notna().any())


def feature_label_map(df: pd.DataFrame) -> dict[int, str]:
    """``{clusterID: display text}`` from the table's ``featureID`` column.

    In a saved model the correspondence is strictly 1:1 (verified across all
    483 production sources), so each entry is a single number. It stops being
    1:1 only once *pending recommendations* are visualized: a merge rewrites
    ``clusterID`` and leaves ``featureID`` alone, so one cluster can end up
    holding two features. Rather than silently picking one, the label then
    names both — ``"4+5"`` — which is exactly what the merge did and reads as
    the explanation of why two tracks became one.
    """
    out: dict[int, str] = {}
    for cid, sub in df.groupby("clusterID"):
        fids = sorted({int(v) for v in sub[FEATURE_ID_COL].dropna()})
        out[int(cid)] = "+".join(str(f) for f in fids) if fids else str(int(cid))
    return out


@dataclass(frozen=True)
class ClusterLabels:
    """How to NAME a cluster on screen — never how to identify one.

    Threaded into the figure builders in place of the bare ``str(cid)`` they
    used to print. The default instance is the identity labelling, so a caller
    that knows nothing about feature IDs keeps today's behaviour.
    """

    mapping: Mapping[int, str] | None = None
    noun: str = "cluster"

    @property
    def is_feature(self) -> bool:
        return self.mapping is not None

    def text(self, cid: int | float) -> str:
        """The display number for ``cid``.

        Falls back to the clusterID when the map has no entry — a cluster
        invented by an edit (a re-ID to a brand-new number) has no feature
        identity, and printing its clusterID is better than printing nothing.
        """
        c = int(cid)
        if self.mapping is None:
            return str(c)
        return self.mapping.get(c, str(c))

    def sort_key(self, cid: int | float) -> tuple[int, float, str]:
        """Order a cluster by the number the READER sees, not by its clusterID.

        In clusterID mode this reproduces the existing order exactly (the
        slices already arrive groupby-sorted), so the legend ordering needs no
        mode branch. In feature-ID mode it is the whole point: clusterIDs
        2/3/4/13 relabel to features 4/2/3/200, which otherwise lists as
        4, 2, 3, 200.

        A merged cluster labelled ``"4+5"`` sorts on its lowest feature, so it
        lands where the reader expects to find feature 4. A label that isn't
        numeric at all (a cluster invented by a re-ID, falling back to its
        clusterID) sorts last rather than throwing.
        """
        text = self.text(cid)
        head = text.split("+", 1)[0]
        try:
            return (0, float(head), text)
        except ValueError:
            return (1, 0.0, text)

    @property
    def legend_title(self) -> str:
        """Title-cased ``noun`` for the symbol legend's heading. Same word as
        the hover line, so a reader never sees "Feature 3" listed under
        "Cluster"."""
        return self.noun.capitalize()

    def badge_suffix(self) -> str:
        """What to append to a figure's source badge, so the numbering in
        force is stated once per figure instead of prefixed onto every label."""
        return "feature IDs" if self.is_feature else ""


#: The plain ``clusterID`` labelling — the default everywhere.
CLUSTER_LABELS = ClusterLabels()


def cluster_labels_for(
    df: pd.DataFrame | None, use_feature_ids: bool
) -> ClusterLabels:
    """Pick the labelling for a table. Returns :data:`CLUSTER_LABELS` whenever
    feature IDs are unwanted or unavailable, so callers need no branch."""
    if not use_feature_ids or not has_feature_ids(df):
        return CLUSTER_LABELS
    return ClusterLabels(mapping=feature_label_map(df), noun="feature")


def feature_ids_default_on(phase: str) -> bool:
    """Whether feature IDs are the DEFAULT numbering for a source in ``phase``.

    Only once the source is ``final``: its cluster set is settled and the
    feature numbers are the ones that will be published. While the review is
    still live (``stage1`` / ``stage2`` / ``open``) the default stays
    ``clusterID``, because that is the numbering every recommendation is
    written in — and feature-ID mode deliberately forbids recommendations.
    Reviewer decision 2026-12-07.
    """
    return phase == "final"
