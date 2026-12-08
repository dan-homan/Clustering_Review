"""Resolve which cluster numbering the UI is showing — and what that implies.

The header's "Show cluster IDs" checkbox is a display toggle with a
behavioural consequence: while feature IDs are on screen, recommendations and
Stage-3 decisions are **disabled**. A reviewer must deliberately switch to
cluster IDs to record anything, because every edit, vote and JSON key is a
clusterID and the feature relabelling does not preserve the reserved ids the
app branches on (see ``data/feature_ids``). Reviewer decision 2026-12-07.

Two callback modules need that answer — ``ui/callbacks`` for the figures and
the Stage-3 panel, ``ui/recommendations_callbacks`` for the reviewer panel and
its autosave/submit guards — so it lives here rather than being duplicated or
threaded through a store.

The checkbox value alone is NOT the answer: a model whose CSV has no
``featureID`` column (any backup, an older run) renders cluster numbers no
matter what the box says, and locking the panel then would be inexplicable.
``feature_ids_active`` therefore checks the displayed model too, so "the plots
are showing feature IDs" and "editing is disabled" can never disagree.
"""

from __future__ import annotations

from ..data.feature_ids import has_feature_ids
from ..data.loader import load_bundle


#: The checkbox's single option value. Ticked = cluster IDs = editable.
CLUSTER_MODE = "cluster"

#: Shown inside the locked panels, so a dimmed panel always states its reason.
LOCK_NOTE = ("🔒 Showing feature IDs — tick “Show cluster IDs” in the header "
             "to make recommendations.")

AGG_LOCK_NOTE = ("🔒 Showing feature IDs — tick “Show cluster IDs” in the "
                 "header to record Stage-3 decisions.")


def wants_cluster_ids(value) -> bool:
    """True when the checkbox asks for clusterID numbering (its default)."""
    return CLUSTER_MODE in (value or [])


def effective_model(model_key: str | None) -> str:
    """``rec:<slug>`` renders the *current* model with that rec applied, so the
    table to inspect for a ``featureID`` column is current's."""
    key = model_key or ""
    return "current" if key.startswith("rec:") else key


def model_has_feature_ids(source_folder: str | None,
                          model_key: str | None) -> bool:
    """Whether the model on screen carries feature IDs. Never raises — a load
    failure means "no feature IDs", which is the safe (editable) answer."""
    if not source_folder or not model_key:
        return False
    try:
        return has_feature_ids(
            load_bundle(source_folder, effective_model(model_key)).cluster_df)
    except Exception:
        return False


def feature_ids_active(value, source_folder: str | None,
                       model_key: str | None) -> bool:
    """True when feature IDs are actually what the reviewer is looking at —
    the one predicate the read-only locks key on."""
    if wants_cluster_ids(value):
        return False
    return model_has_feature_ids(source_folder, model_key)
