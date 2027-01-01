import pytest

from server.flow_replay import remap


def make_control(id, name, kind="button", context="", disabled=False):
    return {
        "id": id,
        "kind": kind,
        "name": name,
        "context": context,
        "value": "",
        "options": None,
        "disabled": disabled,
    }


def make_frame(controls, path="/"):
    return {"path": path, "controls": controls}


def test_delete_temporary_follows_semantic_match_after_list_reversal():
    original = make_frame(
        [
            make_control(1, "Save"),
            make_control(2, "Cancel"),
            make_control(3, "Delete temporary", context="row-7"),
        ]
    )
    current = make_frame(
        [
            make_control(1, "Save"),
            make_control(2, "Delete temporary", context="row-7"),
            make_control(3, "Cancel"),
        ]
    )
    action = {"op": "click", "id": 3}

    result = remap(action, original, current)

    assert result == {"op": "click", "id": 2}
    assert action == {"op": "click", "id": 3}


def test_missing_target_raises():
    original = make_frame([make_control(1, "Save")])
    with pytest.raises(ValueError):
        remap({"op": "click", "id": 99}, original, make_frame([make_control(1, "Save")]))
    with pytest.raises(ValueError):
        remap({"op": "click", "id": 1}, original, make_frame([]))


def test_ambiguous_identical_targets_same_context_raise():
    original = make_frame([make_control(3, "Delete temporary", context="row-7")])
    current = make_frame(
        [
            make_control(2, "Delete temporary", context="row-7"),
            make_control(4, "Delete temporary", context="row-7"),
        ]
    )
    with pytest.raises(ValueError):
        remap({"op": "click", "id": 3}, original, current)


@pytest.mark.parametrize("field,bad", [("kind", "link"), ("name", "Delete permanent")])
def test_changed_kind_or_name_raises(field, bad):
    original = make_frame([make_control(3, "Delete temporary", context="row-7")])
    target = make_control(2, "Delete temporary", context="row-7")
    target[field] = bad
    with pytest.raises(ValueError):
        remap({"op": "click", "id": 3}, original, make_frame([target]))


def test_changed_path_raises():
    original = make_frame([make_control(3, "Delete temporary")], path="/list")
    current = make_frame([make_control(2, "Delete temporary")], path="/other")
    with pytest.raises(ValueError):
        remap({"op": "click", "id": 3}, original, current)


def test_disabled_target_raises():
    original = make_frame([make_control(3, "Delete temporary")])
    current = make_frame([make_control(2, "Delete temporary", disabled=True)])
    with pytest.raises(ValueError):
        remap({"op": "click", "id": 3}, original, current)


def test_reload_retains_action():
    original = make_frame([make_control(1, "Save")], path="/a")
    current = make_frame([], path="/a")
    action = {"op": "reload"}
    assert remap(action, original, current) == action
