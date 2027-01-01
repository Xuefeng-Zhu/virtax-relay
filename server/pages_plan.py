import json
import re


def public(frames):
    return [{k: v for k, v in frame.items() if k != "png"} for frame in frames]


def validate_titles(titles):
    if (
        not isinstance(titles, list)
        or len(titles) != 3
        or any(not isinstance(title, str) for title in titles)
    ):
        raise ValueError("titles must be a list of three strings")
    if any(
        title != title.strip() or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 ,-]{1,31}", title)
        for title in titles
    ):
        raise ValueError("titles must be trimmed and match the allowed format")
    normalized = [title.casefold() for title in titles]
    if len(set(normalized)) != 3:
        raise ValueError("titles must be unique ignoring case")
    if any(
        normalized[i] in normalized[j] or normalized[j] in normalized[i]
        for i in range(3)
        for j in range(i + 1, 3)
    ):
        raise ValueError("titles must not be substrings of one another")


TITLE_RULE = (
    "Use 2-32 characters: start with a letter, then only letters, digits, spaces, commas, or hyphens."
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _flag(v, name):
    for example in v["examples"]:
        if example.get("input") == name:
            value = example.get("expected")
            if type(value) is not int or value not in (0, 1):
                raise ValueError("invalid version decision")
            return bool(value)
    raise ValueError("missing version decision: " + name)


def _creation(probe):
    return [int(s.split(":")[1]) for s in probe["steps"] if s.startswith("add:")]


def plan_prompt(v, initial):
    newest = int(_flag(v, "newestFirst"))
    reopen_all = int(_flag(v, "reopenAll"))
    return (
        "Independent QA planning task. Output exactly one machine-readable JSON object and nothing else: "
        "no markdown, comments, tools, or code. It must have exactly the keys titles and steps; titles is "
        "an array of three strings and steps is an array of action strings. "
        f"Requirement: {v['brief']}. Decisions: newestFirst={newest}, reopenAll={reopen_all}. "
        f"Observed initial home frame, including its DOM rows, links and controls but excluding PNG: {_json(public([initial])[0])}. "
        f"Invent three unique English synthetic todo titles. {TITLE_RULE} No title may be a substring of another. The steps array must contain exactly "
        "six actions: add:0, add:1 and add:2 once each in any order; exactly two done:i actions with distinct "
        "zero-based title indices, each occurring only after that index was added; and open as the last action. "
        "No other actions are allowed. Start at home and use controls only, never direct URLs, CSS or JavaScript. "
        "open means clicking the intended archive/completed link for /completed/. If the baseline lacks that "
        "link or route, plan against the intended Open completed and Home controls without inventing actions. "
        "Return only the probe JSON."
    )


def follow_prompt(v, probe, frames):
    reopen_all = int(_flag(v, "reopenAll"))
    return (
        "Independent QA continuation task based on the real visit observations below, especially the latest "
        "path, visible rows, links and controls. Output exactly one machine-readable JSON object with exactly "
        f"one key, steps, containing an array of 6 to 14 action strings; no markdown, comments, tools or code. "
        f"Requirement: {v['brief']}. reopenAll={reopen_all}. Initial probe: {_json(probe)}. "
        f"Observed frames with PNG excluded: {_json(public(frames))}. "
        "Allowed actions only: reload; home via the Home link; open via the archive link; and reopen:0, "
        "reopen:1 or reopen:2, where the index selects a current zero-based visible archive row. Begin at the "
        "latest observed path and never navigate by URL, CSS or JavaScript. Reload is allowed on either route, "
        "but at least one reload must occur on /completed/. Reopen exactly one distinct completed task, or "
        "exactly two when reopenAll=1; never reopen a task twice or use an invalid visible index. Exercise a "
        "round trip home, revisit the archive through open, return home, and finish with reload while home. "
        "If an expected route or control is missing, plan against the intended Home, Open completed and reopen "
        "controls. Return only the continuation JSON."
    )


JUDGE_RULE = (
    "Respond with one concise sentence under 200 characters summarizing the finding; "
    "no timestamps, arrows, lists, or extra formatting."
)


def judge_prompt(v, probe, frames):
    validate_plan(probe)
    created = _creation(probe)
    done = {int(s.split(":")[1]) for s in probe["steps"] if s.startswith("done:")}
    newest = _flag(v, "newestFirst")
    archive = [i for i in created if i in done]
    if newest:
        archive.reverse()
    created_desc = [
        {"index": i, "title": probe["titles"][i], "createdOrder": n} for n, i in enumerate(created)
    ]
    archive_desc = [{"index": i, "title": probe["titles"][i]} for i in archive]
    required = 2 if _flag(v, "reopenAll") else 1
    return (
        "Act as an independent QA judge. Output exactly one machine-readable JSON object with exactly the keys "
        "pass (boolean) and finding (short plain written analysis string); no markdown, tools, code or extra keys. "
        f"User requirement: {v['brief']}. Executed initial probe: {_json(probe)}. "
        f"Created index/title order, with zero-based createdOrder representing add time: {_json(created_desc)}. "
        f"newestFirst={int(newest)}. Expected initial archive order is {_json(archive_desc)}; newestFirst=1 means "
        "descending createdAt/add time and 0 means ascending. Order by add/createdAt time, never completion time. "
        f"reopenAll={int(_flag(v, 'reopenAll'))}; required distinct reopen count is {required}. "
        f"Observed frames, including rows, checkboxes, links, controls, issues and all store createdAt timestamps, "
        f"with PNG excluded: {_json(public(frames))}. Independently verify causal action order, persistence, visible "
        "titles and completed states, archive ordering against timestamps, reopen count, at least two archive visits, "
        "an archive reload, the home/archive/home round trip, and final home reload. pass must be false for any "
        "nonempty issue, missing intended route/control, invalid transition, wrong order or wrong reopen count. "
        "Do not assume a verdict; return only the judgment JSON. " + JUDGE_RULE
    )


def validate_plan(probe):
    if not isinstance(probe, dict) or set(probe) != {"titles", "steps"}:
        raise ValueError("probe must contain exactly titles and steps")
    titles, steps = probe["titles"], probe["steps"]
    validate_titles(titles)
    if not isinstance(steps, list) or len(steps) != 6 or steps[-1] != "open":
        raise ValueError("initial steps must end in open and contain six actions")
    if any(not isinstance(s, str) for s in steps):
        raise ValueError("actions must be strings")
    added, done = set(), []
    for step in steps[:-1]:
        add = re.fullmatch(r"add:([0-2])", step)
        complete = re.fullmatch(r"done:([0-2])", step)
        if add:
            index = int(add.group(1))
            if index in added:
                raise ValueError("duplicate add")
            added.add(index)
        elif complete:
            index = int(complete.group(1))
            if index not in added:
                raise ValueError("done precedes add")
            done.append(index)
        else:
            raise ValueError("invalid initial action")
    if added != {0, 1, 2} or len(done) != 2 or len(set(done)) != 2:
        raise ValueError("requires three adds and two distinct done actions")


def validate_follow(v, probe, follow):
    validate_plan(probe)
    newest = _flag(v, "newestFirst")
    required = 2 if _flag(v, "reopenAll") else 1
    if not isinstance(follow, dict) or set(follow) != {"steps"}:
        raise ValueError("follow must contain exactly steps")
    steps = follow["steps"]
    if not isinstance(steps, list) or not 6 <= len(steps) <= 14:
        raise ValueError("follow requires 6 to 14 steps")
    if any(not isinstance(s, str) for s in steps):
        raise ValueError("actions must be strings")
    created = _creation(probe)
    if newest:
        created.reverse()
    completed = {int(s.split(":")[1]) for s in probe["steps"] if s.startswith("done:")}
    reopened, route, visits, homes = set(), "/completed/", 1, 0
    archive_reload = False
    for step in steps:
        if step == "reload":
            archive_reload |= route == "/completed/"
        elif step == "home":
            if route != "/completed/":
                raise ValueError("home is only valid from archive")
            route, homes = "/", homes + 1
        elif step == "open":
            if route != "/":
                raise ValueError("open is only valid from home")
            route, visits = "/completed/", visits + 1
        else:
            match = re.fullmatch(r"reopen:([0-2])", step)
            if not match or route != "/completed/":
                raise ValueError("invalid reopen action or route")
            rows = [i for i in created if i in completed and i not in reopened]
            index = int(match.group(1))
            if index >= len(rows):
                raise ValueError("invalid visible archive index")
            task = rows[index]
            if task in reopened:
                raise ValueError("repeat reopen")
            reopened.add(task)
    if len(reopened) != required:
        raise ValueError("wrong reopen count")
    if not archive_reload:
        raise ValueError("archive reload required")
    if visits < 2 or homes < 2:
        raise ValueError("archive revisit and home round trip required")
    if steps[-1] != "reload" or route != "/":
        raise ValueError("final action must be reload at home")
