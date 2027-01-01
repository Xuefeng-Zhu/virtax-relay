"""Pure planning over a pinned JSON definition and successful step outputs.

Each scope is a DAG. Steps without dependencies can run concurrently. A node
can read its scope's input and the outputs of its transitive dependencies via
{"$ref": "input.field"} or {"$ref": "steps.id.field"}. The only expression
operator is {"$eq": [left, right]}. Referenced data is never evaluated as code.

Nested scopes have their own inputs and ids. Paths are child/id, branch/then/id
or branch/else/id, and loop/0/id. A composite emits a synthetic result step
after its children finish so its parent can join on one persisted output.
Repeat is sequential: each iteration receives {index, value}, initially the
node input and then the previous body output. Zero iterations return the input.
"""

import json
import re
from graphlib import TopologicalSorter

MAX_DEFINITION_BYTES = 256 * 1024
MAX_SCOPES_DEEP = 8
MAX_STEPS = 512  # after expansion, including both branches of every decision
MAX_PATH_LENGTH = 192
MAX_REPEAT = 100
MAX_ATTEMPTS = 100
MAX_SECONDS = 365 * 86400
MAX_VALUE_BYTES = 1024 * 1024

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_REQUIRED = {
    "activity": {"name"},
    "sleep": {"seconds"},
    "signal": {"name"},
    "approval": {"name"},
    "child": {"workflow"},
    "if": {"condition", "then", "else"},
    "repeat": {"times", "body"},
}


def max_attempts(node):
    return node.get("attempts", 2 if node.get("checkpoint") == "virtax-point" else 1)


def _check_size(value, limit):
    # Repeated references can turn a small expression into enormous JSON.
    try:
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for chunk in encoder.iterencode(value):
            limit -= len(chunk.encode("utf-8"))
            if limit < 0:
                raise ValueError("workflow JSON exceeds size limit")
    except (TypeError, RecursionError, UnicodeError) as exc:
        raise ValueError("invalid workflow JSON") from exc


def check_value(value) -> None:
    """Require bounded, round-trippable JSON data, without interpreting expressions."""
    _check_size(value, MAX_VALUE_BYTES)

    def visit(item, depth):
        if depth > 64:
            raise ValueError("workflow value too deep")
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str or "\x00" in key:
                    raise ValueError("invalid object key")
                visit(child, depth + 1)
        elif type(item) is list:
            for child in item:
                visit(child, depth + 1)
        elif type(item) not in (str, int, float, bool, type(None)) or (
            type(item) is str and "\x00" in item
        ):
            raise ValueError("invalid JSON value")

    visit(value, 0)


def _expression(value, visible, depth=0):
    if depth > 32:
        raise ValueError("expression too deep")
    if type(value) is list:
        for item in value:
            _expression(item, visible, depth + 1)
    elif type(value) is dict:
        if any(type(k) is not str or "\x00" in k for k in value):
            raise ValueError("invalid object key")
        if "$ref" in value:
            ref = value["$ref"]
            if len(value) != 1 or type(ref) is not str or "\x00" in ref:
                raise ValueError("invalid reference")
            parts = ref.split(".")
            if "" in parts or not (
                parts[0] == "input" or (parts[0] == "steps" and len(parts) > 1 and parts[1] in visible)
            ):
                raise ValueError("reference outside the declared dependencies")
            return
        if "$eq" in value:
            args = value["$eq"]
            if len(value) != 1 or type(args) is not list or len(args) != 2:
                raise ValueError("equality requires exactly two operands")
        elif any(k.startswith("$") for k in value):
            raise ValueError("unknown expression")
        for item in value.values():
            _expression(item, visible, depth + 1)
    elif type(value) not in (str, int, float, bool, type(None)) or (
        type(value) is str and "\x00" in value
    ):
        raise ValueError("invalid JSON literal")


def _validate_scope(scope, depth, prefix_length=0):
    if depth > MAX_SCOPES_DEEP:
        raise ValueError("too many nested workflows")
    if type(scope) is not dict or set(scope) - {"steps", "output"}:
        raise ValueError("invalid workflow fields")
    steps = scope.get("steps")
    if type(steps) is not dict or len(steps) > MAX_STEPS or (not steps and not depth):
        raise ValueError("invalid workflow steps")
    deps = {}
    for key, node in steps.items():
        if type(key) is not str or not _ID.fullmatch(key) or type(node) is not dict:
            raise ValueError("invalid step id or node")
        after = node.get("after", [])
        if type(after) is not list or any(type(k) is not str or k not in steps for k in after):
            raise ValueError(f"invalid dependency for {key}")
        if len(after) != len(set(after)):
            raise ValueError(f"duplicate dependency for {key}")
        deps[key] = after

    cost = len(steps)
    ancestors = {}
    # CycleError is a ValueError. Sorting here also makes every ancestor
    # available before validating references in a dependent node.
    for key in TopologicalSorter(deps).static_order():
        node = steps[key]
        path_length = prefix_length + len(key)
        if path_length > MAX_PATH_LENGTH:
            raise ValueError("step path too long")
        visible = set(deps[key])
        for parent in deps[key]:
            visible.update(ancestors[parent])
        ancestors[key] = visible
        kind = node.get("kind")
        if type(kind) is not str or kind not in _REQUIRED:
            raise ValueError(f"invalid kind for {key}")
        required = _REQUIRED[kind]
        allowed = required | {"kind", "after", "input"}
        if kind == "activity":
            allowed.update(("attempts", "backoff", "checkpoint"))
        if set(node) - allowed or not required <= node.keys():
            raise ValueError(f"invalid fields for {key}")
        if "name" in node and (type(node["name"]) is not str or not _NAME.fullmatch(node["name"])):
            raise ValueError(f"invalid name for {key}")
        for field in ("seconds", "backoff"):
            number = node.get(field, 0)
            if type(number) not in (int, float) or not 0 <= number <= MAX_SECONDS:
                raise ValueError(f"invalid {field} for {key}")
        _expression(node.get("input"), visible)
        if kind == "activity":
            attempts = max_attempts(node)
            if type(attempts) is not int or not 1 <= attempts <= MAX_ATTEMPTS:
                raise ValueError(f"invalid attempts for {key}")
            if "checkpoint" in node and (node["checkpoint"] != "virtax-point" or attempts != 2):
                raise ValueError("virtax-point requires one source and one recovery delivery")
        elif kind == "child":
            cost += _validate_scope(node["workflow"], depth + 1, path_length + 1)
        elif kind == "if":
            condition = node["condition"]
            _expression(condition, visible)
            if type(condition) is not bool and not (
                type(condition) is dict and ("$ref" in condition or "$eq" in condition)
            ):
                raise ValueError("condition must produce a boolean")
            for arm in ("then", "else"):
                cost += _validate_scope(node[arm], depth + 1, path_length + len(arm) + 2)
        elif kind == "repeat":
            times = node["times"]
            if type(times) is not int or not 0 <= times <= MAX_REPEAT:
                raise ValueError(f"invalid repeat count for {key}")
            longest_prefix = path_length + len(str(max(0, times - 1))) + 2
            cost += times * max(1, _validate_scope(node["body"], depth + 1, longest_prefix))
        if cost > MAX_STEPS:
            raise ValueError("workflow expansion too large")
    _expression(scope.get("output"), steps)
    return cost


def validate(definition: dict) -> None:
    """Validate the whole graph, including unselected branches, before starting."""
    _check_size(definition, MAX_DEFINITION_BYTES)
    _validate_scope(definition, 0)


def _resolve(expr, inputs, outputs):
    if type(expr) is list:
        return [_resolve(v, inputs, outputs) for v in expr]
    if type(expr) is not dict:
        return expr
    if "$ref" in expr:
        parts = expr["$ref"].split(".")
        value = inputs if parts[0] == "input" else outputs
        for part in parts[1:]:
            if type(value) is dict and part in value:
                value = value[part]
            elif (
                type(value) is list
                and re.fullmatch(r"0|[1-9][0-9]{0,8}", part)
                and int(part) < len(value)
            ):
                value = value[int(part)]
            else:
                raise ValueError("reference has no value")
        return value
    if "$eq" in expr:
        left, right = _resolve(expr["$eq"], inputs, outputs)
        # Match JSON values, without Python's implicit True == 1.
        check_value(left)
        check_value(right)
        return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)
    return {k: _resolve(v, inputs, outputs) for k, v in expr.items()}


def _scope(scope, inputs, completed, prefix):
    steps = scope["steps"]
    outputs = {key: completed[prefix + key] for key in steps if prefix + key in completed}
    ready = []
    for key in sorted(steps):
        node = steps[key]
        if key in outputs or not all(dep in outputs for dep in node.get("after", [])):
            continue
        path = prefix + key
        value = inputs
        if "input" in node:
            value = _resolve(node["input"], inputs, outputs)
            check_value(value)
        kind = node["kind"]
        if kind == "child":
            pending, value = _scope(node["workflow"], value, completed, path + "/")
        elif kind == "if":
            condition = _resolve(node["condition"], inputs, outputs)
            if type(condition) is not bool:
                raise ValueError("condition did not produce a boolean")
            arm = "then" if condition else "else"
            pending, value = _scope(node[arm], value, completed, f"{path}/{arm}/")
        elif kind == "repeat":
            pending = []
            for index in range(node["times"]):
                args = {"index": index, "value": value}
                pending, value = _scope(node["body"], args, completed, f"{path}/{index}/")
                if pending:
                    break
        else:
            ready.append((path, {**node, "input": value}))
            continue
        ready.extend(pending or [(path, {"kind": "result", "value": value})])

    if ready:
        return ready, None
    result = _resolve(scope["output"], inputs, outputs) if "output" in scope else outputs
    check_value(result)
    return [], result


def plan(
    definition: dict, inputs, completed: dict[str, object]
) -> tuple[list[tuple[str, dict]], object]:
    """Return all runnable (path, node) pairs, or ([], output) when finished.

    The store must deduplicate paths already scheduled or waiting. Only a
    committed successful output in completed satisfies an edge, including null.
    """
    validate(definition)
    check_value(inputs)
    return _scope(definition, inputs, completed, "")
