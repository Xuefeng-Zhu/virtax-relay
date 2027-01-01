"""The graph interpreter consumes immutable definitions and committed results only."""

import json

import pytest

from durable import graph


def ref(path):
    return {"$ref": path}


def activity(**kwargs):
    return {"kind": "activity", "name": "sample.run", **kwargs}


def flow(**nodes):
    return {"steps": nodes}


def test_parallel_join_waits_for_all_dependencies_and_preserves_null():
    spec = flow(
        join=activity(after=["b", "a"], input=[ref("steps.a"), ref("steps.b.rows.1")]),
        b=activity(input=ref("input.payload"), attempts=3, backoff=0.25),
        a=activity(),
    )
    original = json.dumps(spec)
    data = {"payload": {"$ref": "steps.join"}}  # Incoming data is literal.
    assert graph.plan(spec, data, {}) == (
        [("a", activity(input=data)), ("b", activity(input=data["payload"], attempts=3, backoff=0.25))],
        None,
    )
    completed = {"b": {"rows": ["first", "second"]}}
    assert graph.plan(spec, data, completed) == ([("a", activity(input=data))], None)
    completed["a"] = None
    assert graph.plan(spec, data, completed) == (
        [("join", activity(after=["b", "a"], input=[None, "second"]))],
        None,
    )
    assert json.dumps(spec) == original
    assert "join" not in completed
    completed["join"] = False
    assert graph.plan(spec, data, completed) == ([], completed)


@pytest.mark.parametrize("answer,arm", [(False, "else"), (True, "then"), (1, "else")])
def test_branch_transitive_reference_and_scoped_result(answer, arm):
    branch = {
        "kind": "if",
        "condition": {"$eq": [ref("steps.gate"), True]},
        "input": ref("steps.source"),
        "after": ["gate"],
        "then": flow(work=activity()),
        "else": flow(work=activity()),
    }
    spec = flow(
        source={"kind": "signal", "name": "uploaded"},
        gate={"kind": "approval", "name": "owner", "after": ["source"]},
        branch=branch,
        work={"kind": "sleep", "seconds": 0.1, "after": ["branch"]},
    )
    spec["output"] = ref("steps.branch.work")
    completed = {"source": "payload", "gate": answer}
    path = f"branch/{arm}/work"
    assert graph.plan(spec, None, completed) == ([(path, activity(input="payload"))], None)
    completed[path] = "ok"
    assert graph.plan(spec, None, completed) == (
        [("branch", {"kind": "result", "value": {"work": "ok"}})],
        None,
    )
    completed["branch"] = {"work": "ok"}
    assert graph.plan(spec, None, completed)[0][0][0] == "work"
    completed["work"] = None
    assert graph.plan(spec, None, completed) == ([], "ok")


def test_child_and_repeat_use_stable_paths_and_restart_at_first_missing_iteration():
    body = {**flow(step=activity()), "output": ref("steps.step")}
    child = {
        **flow(loop={"kind": "repeat", "times": 3, "body": body}),
        "output": ref("steps.loop"),
    }
    spec = flow(step={"kind": "child", "workflow": child, "input": 12}, other=activity())
    done = {"step/loop/0/step": 13, "step/loop/1/step": 14}
    expected = [
        ("other", activity(input={})),
        ("step/loop/2/step", activity(input={"index": 2, "value": 14})),
    ]
    assert graph.plan(spec, {}, done) == (expected, None)
    done.update({"other": [], "step/loop/2/step": 15})
    for path in ("step/loop", "step"):
        assert graph.plan(spec, {}, done) == ([(path, {"kind": "result", "value": 15})], None)
        done[path] = 15
    assert graph.plan(spec, {}, done) == ([], {"step": 15, "other": []})


def test_empty_branch_and_zero_iterations():
    spec = flow(
        skip={"kind": "if", "condition": False, "then": flow(x=activity()), "else": flow()},
        loop={"kind": "repeat", "times": 0, "body": flow(x=activity())},
    )
    assert graph.plan(spec, "initial", {}) == (
        [("loop", {"kind": "result", "value": "initial"}), ("skip", {"kind": "result", "value": {}})],
        None,
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        flow(),
        {"steps": []},
        {"steps": {"a/b": activity()}},
        {"steps": {"a.b": activity()}},
        {"steps": {3: activity()}},
        {**flow(x=activity()), "extra": 1},
        {**flow(x=activity()), "output": ref("steps.missing")},
        flow(x=activity(after=["y"]), y=activity(after=["x"])),
        flow(x=activity(after=["x"])),
        flow(x=activity(after=["missing"])),
        flow(x=activity(), y=activity(after=["x", "x"])),
        flow(x=activity(), y=activity(input=ref("steps.x"))),
        flow(x=activity(), y=activity(after="x")),
        flow(x={"kind": "result", "value": True}),
        flow(x={"kind": "activity"}),
        flow(x={"kind": "signal", "name": "bad/name"}),
        flow(x={"kind": "sleep", "seconds": False}),
        flow(x={"kind": "sleep", "seconds": -0.01}),
        flow(x={"kind": "sleep", "seconds": graph.MAX_SECONDS + 1}),
        flow(x={"kind": "child", "workflow": flow(y=activity(input=ref("steps.x")))}),
        flow(x={"kind": "if", "condition": 1, "then": flow(), "else": flow()}),
        flow(x={"kind": "if", "condition": False, "then": flow(y=activity(name="")), "else": flow()}),
        flow(x={"kind": "repeat", "times": True, "body": flow()}),
        flow(x={"kind": "repeat", "times": graph.MAX_REPEAT + 1, "body": flow()}),
        flow(x=activity(input=ref("input."))),
        flow(x=activity(input=ref("steps"))),
        flow(x=activity(input={"$ref": "input", "extra": 0})),
        flow(x=activity(input={"$eq": [1, 2, 3]})),
        flow(x=activity(input={"$unsupported": 1})),
        flow(x=activity(input={"key": [object()]})),
        flow(x=activity(input={"key": float("nan")})),
        flow(x=activity(input={"key": "a\x00b"})),
        flow(x=activity(input={0: 2})),
        flow(x=activity(input="字" * (graph.MAX_DEFINITION_BYTES // 3))),
        flow(x=activity(attempts=True)),
        flow(x=activity(attempts=0)),
        flow(x=activity(attempts=graph.MAX_ATTEMPTS + 1)),
        flow(x=activity(backoff=-1)),
        flow(x=activity(unknown=0)),
    ],
)
def test_invalid_definitions_rejected_before_running(bad):
    with pytest.raises(ValueError):
        graph.validate(bad)


def test_depth_and_expansion_bounds():
    spec = flow(x=activity())
    for _ in range(graph.MAX_SCOPES_DEEP + 1):
        spec = flow(child={"kind": "child", "workflow": spec})
    with pytest.raises(ValueError, match="nested"):
        graph.validate(spec)
    loop = {"kind": "repeat", "times": graph.MAX_REPEAT, "body": flow(x=activity())}
    with pytest.raises(ValueError, match="expansion"):
        graph.validate(flow(x={**loop, "body": flow(inner=loop)}))
    growing = {**flow(), "output": [ref("input.value"), ref("input.value")]}
    with pytest.raises(ValueError, match="size"):
        graph.plan(flow(x={**loop, "body": growing}), "x" * 4096, {})


def test_runtime_mismatches_fail_closed():
    with pytest.raises(ValueError, match="no value"):
        graph.plan(flow(x=activity(input=ref("input.2"))), ["only"], {})
    branch = {"kind": "if", "condition": ref("input"), "then": flow(), "else": flow()}
    with pytest.raises(ValueError, match="boolean"):
        graph.plan(flow(x=branch), "true", {})


def test_approval_path_length_bound_includes_branch_and_iteration_components():
    prefix = "p" * 64

    def nested(length):
        body = flow(**{"a" * length: {"kind": "approval", "name": "yes"}})
        loop = {"kind": "repeat", "times": 11, "body": body}
        branch = {"kind": "if", "condition": True, "then": flow(**{prefix: loop}), "else": flow()}
        return flow(**{prefix: branch})

    available = graph.MAX_PATH_LENGTH - len(f"{prefix}/then/{prefix}/10/")
    graph.validate(nested(available))
    with pytest.raises(ValueError, match="path"):
        graph.validate(nested(available + 1))


@pytest.mark.parametrize(
    "data",
    [float("inf"), {"bad": (1,)}, {"\x00": 1}, ["\x00"], {0: 1}, b"raw", "a" * graph.MAX_VALUE_BYTES],
    ids=["infinite", "tuple", "nul-key", "nul", "numeric-key", "bytes", "oversize"],
)
def test_dynamic_inputs_must_roundtrip_as_json(data):
    with pytest.raises(ValueError):
        graph.plan(flow(x=activity()), data, {})


def test_oversize_expansion_blocked_before_activity():
    spec = flow(x=activity(input=[ref("input"), ref("input")]))
    with pytest.raises(ValueError, match="size"):
        graph.plan(spec, "a" * (graph.MAX_VALUE_BYTES // 2), {})
