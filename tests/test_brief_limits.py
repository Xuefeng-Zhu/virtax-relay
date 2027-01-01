import copy

import pytest

from server.brief_limits import selected, unsupported


def _plan():
    return {
        "goal": "Ship the feature",
        "checks": [
            "units pass",
            "lint clean",
            "Drag the card to the done column",
        ],
        "out_of_scope": ["legacy parser"],
        "question": {
            "ask": "Which path?",
            "options": [
                {"answer": "fast", "tradeoff": "risky", "check": "quick win"},
                {"answer": "safe", "tradeoff": "slow", "check": "full verify"},
            ],
            "recommend": 1,
        },
    }


class TestUnsupported:
    def test_english_drag_is_unsupported(self):
        assert unsupported("Drag the card to the done column")

    def test_chinese_drag_is_unsupported(self):
        assert unsupported("请拖拽卡片到完成列")

    def test_normal_check_is_supported(self):
        assert not unsupported("units pass")


class TestSelectedHappyPath:
    def test_basic_choice_with_exclusion(self):
        plan = _plan()
        result = selected(plan, [2], 1, "pick the safe path")
        assert isinstance(result, dict)
        assert result["goal"] == "Ship the feature"
        assert result["checks"] == [
            "units pass",
            "lint clean",
            "full verify",
            "pick the safe path",
        ]
        assert "Deferred: Drag the card to the done column" in result["out_of_scope"]
        assert "legacy parser" in result["out_of_scope"]

    def test_no_exclusions_keeps_all_base_checks(self):
        plan = _plan()
        plan["checks"] = ["units pass", "lint clean"]
        result = selected(plan, [], 0, "go fast")
        assert result["checks"] == [
            "units pass",
            "lint clean",
            "quick win",
            "go fast",
        ]
        assert not any(c.startswith("Deferred:") for c in result["out_of_scope"])

    def test_all_excluded_is_denied(self):
        plan = _plan()
        with pytest.raises(ValueError):
            selected(plan, [0, 1, 2], 1, "amend")

    def test_no_question(self):
        plan = _plan()
        plan["question"] = None
        plan["checks"] = ["units pass"]
        result = selected(plan, [], None, None)
        assert result["checks"] == ["units pass"]
        assert result["out_of_scope"] == ["legacy parser"]


class TestInvalidExclusions:
    @pytest.mark.parametrize(
        "excluded",
        [
            [1, 0],  # not sorted
            [0, 0],  # duplicates
            [-1],  # negative
            [99],  # out of range
            [True],  # bool is not a strict int
            [0.0],  # float
            ["0"],  # string
            [0, 2, 1],  # unsorted valid indices
        ],
    )
    def test_invalid_exclusion_raises(self, excluded):
        plan = _plan()
        plan["checks"] = ["a", "b", "c"]
        with pytest.raises(ValueError):
            selected(plan, excluded, 1, "amend")


class TestMissingChoice:
    def test_unknown_decision_raises(self):
        plan = _plan()
        plan["checks"] = ["units pass"]
        with pytest.raises(ValueError):
            selected(plan, [], "nonexistent", "amend")

    def test_none_decision_with_question_raises(self):
        plan = _plan()
        plan["checks"] = ["units pass"]
        with pytest.raises(ValueError):
            selected(plan, [], None, "amend")


class TestDeniedImpossibleCoverage:
    def test_unsupported_check_not_excluded_raises(self):
        plan = _plan()
        # index 2 is "Drag the card..." and is NOT excluded
        with pytest.raises(ValueError):
            selected(plan, [], 1, "amend")

    def test_unsupported_check_excluded_is_deferred(self):
        plan = _plan()
        result = selected(plan, [2], 1, "amend")
        assert "Deferred: Drag the card to the done column" in result["out_of_scope"]
        assert not any("Drag the card" in c for c in result["checks"])

    def test_chinese_unsupported_not_excluded_raises(self):
        plan = _plan()
        plan["checks"] = ["ok", "请拖拽卡片"]
        with pytest.raises(ValueError):
            selected(plan, [0], 1, "amend")


class TestImmutability:
    def test_inputs_not_mutated(self):
        plan = _plan()
        excluded = [2]
        snapshot = copy.deepcopy(plan)
        selected(plan, excluded, 1, "amend")
        assert plan == snapshot
        assert excluded == [2]
