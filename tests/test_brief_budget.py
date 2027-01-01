def test_budget():
    from server.brief_events import _build_sequences
    seen_replans = set()
    for seq in _build_sequences():
        tags = [tag for kind, tag, step in seq if kind == "flow_intent"]
        assert len(tags) <= 9, f"too many flow_intent in {seq!r}"
        replans = [t for t in tags if t.startswith("replan") or t == "rediagnose"]
        assert len(replans) <= 1, f"multiple replans in {seq!r}"
        seen_replans.update(replans)
    assert {"replan1", "replan2", "rediagnose"} <= seen_replans, f"missing replans: {seen_replans!r}"
