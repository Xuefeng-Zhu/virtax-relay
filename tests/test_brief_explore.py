import pytest

from server.brief_explore import run, validate


def _frame(seq, action, controls):
    return {"seq": seq, "path": "/", "text": "x", "action": action, "controls": controls}


def _base_controls():
    return [
        {"id": 0, "kind": "text", "name": "Qty"},
        {"id": 1, "kind": "button", "name": "Save", "disabled": True},
    ]


def _make_step(frames, drift=True):
    state = {"n": 0}

    def step(action):
        state["n"] += 1
        controls = frames[-1]["controls"]
        if drift and state["n"] == 1:
            # first step: new button steals id 1, Save becomes enabled id 2
            controls = [
                {"id": 0, "kind": "text", "name": "Qty", "value": "5"},
                {"id": 1, "kind": "button", "name": "Different"},
                {"id": 2, "kind": "button", "name": "Save", "disabled": False},
            ]
        frames.append(_frame(frames[-1]["seq"] + 1, action, controls))

    return step


def _make_ask(frames, turns, calls, plan):
    script = []

    def ask(tag, role, prompt):
        calls.append((tag, prompt))
        turns[tag] = {"prompt": prompt}
        for known, actions in script:
            if known == prompt:
                return {"reason": "demo run", "actions": [dict(a) for a in actions]}
        actions = plan.get(frames[-1]["action"].get("op"), [])
        script.append((prompt, actions))
        return {"reason": "demo run", "actions": [dict(a) for a in actions]}

    return ask


def test_explore1_fill_then_click_save():
    frames = [_frame(0, {"op": "start"}, _base_controls())]
    turns, calls = {}, []
    ask = _make_ask(frames, turns, calls, {
        "start": [{"op": "fill", "id": 0, "value": "5"}, {"op": "click", "id": 1}],
        "click": [{"op":"reload"}],
    })

    run("brief", frames, ask, _make_step(frames))

    fill = frames[1]["action"]
    assert (fill.get("op"), fill.get("id"), fill.get("value")) == ("fill", 0, "5")
    click = frames[2]["action"]
    assert click.get("op") == "click"
    assert click.get("id") == 2  # actual click lands on Save's new id
    names = {c["id"]: c["name"] for c in frames[-1]["controls"]}
    assert names.get(1) == "Different" and names.get(2) == "Save"
    assert turns == {tag: {"prompt": prompt} for tag, prompt in calls}

    validate("brief", frames, ask, turns)

    frames[-1]["action"] = {**frames[-1]["action"], "id": 99}  # mutate action id
    with pytest.raises(ValueError):
        validate("brief", frames, ask, turns)


def test_explore2_command_reload_without_id():
    frames = [_frame(0, {"op": "start"}, _base_controls())]
    turns, calls = {}, []
    ask = _make_ask(frames, turns, calls, {
        "start": [{"op": "reload"}], "reload": [{"op": "reload"}],
    })

    run("brief", frames, ask, _make_step(frames, drift=False))

    action = frames[-1]["action"]
    assert action.get("op") == "reload"
    assert "id" not in action
    assert turns == {tag: {"prompt": prompt} for tag, prompt in calls}
    validate("brief", frames, ask, turns)

def click(i): return {'op': 'click', 'id': i}
def frame(hide=(), seq=0, action=None):
    return {'seq': seq, 'action': action or {'op':'start'}, 'text':'x', 'path': '/', 'controls': [{'kind': 'button', 'name': f'b{i}', 'id': i,
            'context': '', 'disabled': False} for i in range(4) if i not in hide]}
def make(plans, fail=None):
    frames, clicks, calls = [frame()], [], []
    def step(action, *_, **__):
        if fail: raise fail
        clicks.append(action['id'])
        frames.append(frame(hide=(1,),seq=len(frames),action=action))
        return frames[-1]
    def ask(tag, mode, prompt):
        calls.append((tag, [c['id'] for c in frames[-1]['controls']]))
        return {'reason': 'Test', 'actions': [dict(a) for a in plans.get(tag, [])]}
    return frames, clicks, calls, ask, step

def test_replan_targets_latest_frame():
    frames, clicks, calls, ask, step = make({
        'explore1': [click(0), click(1)], 'replan1': [click(2)], 'explore2': [click(3)]})
    run('brief', frames, ask, step)
    assert clicks == [0, 2, 3]
    tags = [t for t, _ in calls]
    assert tags[:3] == ['explore1', 'replan1', 'explore2'] and tags.count('replan1') == 1
    assert calls[0][1] == [0, 1, 2, 3] and calls[1][1] == [0, 2, 3]

@pytest.mark.parametrize('bad_id', [0, 1])  # 0=duplicate, 1=invalid (hidden)
def test_bad_replan_raises_value_error_no_repeat(bad_id):
    frames, clicks, calls, ask, step = make({
        'explore1': [click(0), click(1)], 'replan1': [click(bad_id)]})
    with pytest.raises(ValueError): run('brief', frames, ask, step)
    assert clicks == [0] and [t for t, _ in calls] == ['explore1', 'replan1']

def test_step_error_never_replans():
    frames, clicks, calls, ask, step = make({'explore1': [click(0), click(1)]}, fail=RuntimeError('boom'))
    with pytest.raises(RuntimeError): run('brief', frames, ask, step)
    assert [t for t, _ in calls] == ['explore1']
