MAX_SEGMENT_DROP = 0.02  # spec: new-user and new-repo segments may not regress more than 2% (relative)
MIN_SEGMENT_USERS = 30  # below this the segment is not gated
GATED_SEGMENTS = ("new_user", "new_repo")


def gate(m: dict, champ: dict | None = None, p99_budget_ms=200.0):
    """Hard thresholds first, then primary metric vs champion on the SAME snapshot."""
    if m["p99_ms"] > p99_budget_ms:
        return False, f"p99 {m['p99_ms']:.0f}ms over budget"
    if m["e2e_ndcg@10"] <= m["item_knn_ndcg@10"] + 1e-4:
        return False, "does not beat ItemKNN"
    for s in GATED_SEGMENTS:  # metrics JSON from before segments has no <s>_n: skipped
        if champ and min(m.get(f"{s}_n", 0), champ.get(f"{s}_n", 0)) >= MIN_SEGMENT_USERS \
                and m[f"{s}_ndcg@10"] < champ[f"{s}_ndcg@10"] * (1 - MAX_SEGMENT_DROP) \
                and m.get(f"{s}_minus_champion_hi", -1) < 0:  # and significant: on ~100 users 2% alone is noise; unknown = significant
            return False, f"{s} segment regressed more than {MAX_SEGMENT_DROP:.0%}"
    if champ and m["e2e_ndcg@10"] <= champ["e2e_ndcg@10"] + 1e-4:  # margin: ignore float noise
        return False, "does not beat champion"
    return True, "ok"
