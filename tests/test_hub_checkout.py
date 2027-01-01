"""Local files only. No Git repository, provider or database is required."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from server.hub.checkout import Checkout
from server.hub.identity import digest
from server.hub.workspace import WorkspaceError, tree, tree_digest

BASE = {"src/api.py": b"original", "README": b"keep"}
ONE = BASE | {"src/api.py": b"edit", "src/nested/data": b"\x00\xff"}
TWO = {"src/other.py": b"v2"}
OPTIONS = dict(
    repo="org/repo", base_sha="a" * 40, scope=("p", "e", 3, "s", "t", "b"), authorize=lambda op: None
)
OP = dict(
    id="edit1",
    kind="agent",
    project_id="p",
    environment_id="e",
    generation=3,
    service_id="s",
    intent=dict(task_id="t", branch_id="b"),
)


@pytest.fixture
def checkout(tmp_path):
    store = Checkout(tmp_path / "checkout", **OPTIONS)
    assert store.initialize(BASE) == tree_digest(BASE)
    return store


def test_reopen_keeps_original_and_all_published_trees(checkout):
    assert checkout.compare_and_set(OP, tree_digest(BASE), ONE)
    again = Checkout(checkout.root, **OPTIONS)
    again.initialize(BASE)
    assert again.read(OP) == ONE
    assert (again.root / tree_digest(ONE) / "src/nested/data").read_bytes() == b"\x00\xff"
    assert again.compare_and_set(dict(OP, id="edit2"), tree_digest(ONE), TWO)
    assert checkout.base_files(OP) == BASE and checkout.read(OP) == TWO
    assert checkout.read_tree(OP, tree_digest(ONE)) == ONE
    with pytest.raises(WorkspaceError):
        again.initialize(TWO)
    with pytest.raises(WorkspaceError):
        again.compare_and_set(OP, tree_digest(TWO), BASE)
    with pytest.raises(WorkspaceError):
        again.read_tree(OP, "../other")


def test_delivery_gets_exact_reviewed_tree_after_more_edits(checkout):
    checkout.compare_and_set(OP, tree_digest(BASE), ONE)
    checkout.compare_and_set(dict(OP, id="second"), tree_digest(ONE), TWO)
    manifest = dict(
        repo=checkout.repo, base_sha=checkout.base_sha, files=tree(ONE), tree_sha256=tree_digest(ONE)
    )
    candidate = dict(id="c", task_id="t", project_id="p", manifest=manifest, digest=digest(manifest))
    intent = dict(OP["intent"], candidate_id="c", digest=candidate["digest"])
    delivery = dict(OP, kind="deliver", intent=intent)
    assert checkout.candidate_files(delivery, candidate) == ONE
    for changed in (dict(id="z"), dict(task_id="z"), dict(project_id="z"), dict(digest="x")):
        with pytest.raises(WorkspaceError):
            checkout.candidate_files(delivery, candidate | changed)
    for changed in (
        dict(files=tree(TWO)),
        dict(tree_sha256=tree_digest(TWO)),
        dict(repo="other/repo"),
        dict(base_sha="b" * 40),
    ):
        candidate["manifest"] = manifest | changed
        candidate["digest"] = intent["digest"] = digest(candidate["manifest"])
        with pytest.raises(WorkspaceError):
            checkout.candidate_files(delivery, candidate)


def test_authority_lost_before_publication(checkout):
    calls = []

    def revoke(op):
        calls.append(op)
        if len(calls) == 2:
            raise WorkspaceError("lease lost")

    writer = Checkout(checkout.root, **dict(OPTIONS, authorize=revoke))
    with pytest.raises(WorkspaceError, match="lease lost"):
        writer.compare_and_set(OP, tree_digest(BASE), ONE)
    assert checkout.read(OP) == BASE
    with pytest.raises(WorkspaceError):
        checkout.read_tree(OP, tree_digest(ONE))
    assert checkout.compare_and_set(OP, tree_digest(BASE), ONE)


def test_competing_writers_cannot_both_publish(checkout):
    start = Barrier(2)

    def write(files):
        writer = Checkout(checkout.root, **OPTIONS)
        start.wait(timeout=5)
        try:
            return writer.compare_and_set(dict(OP, id=tree_digest(files)), tree_digest(BASE), files)
        except WorkspaceError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, [ONE, TWO]))
    assert sum(results) == 1
    assert checkout.read(OP) == (ONE if results[0] else TWO)


def test_only_one_branch_can_initialize_a_shared_path(tmp_path):
    start = Barrier(2)

    def initialize(branch):
        options = dict(OPTIONS, scope=OPTIONS["scope"][:-1] + (branch,))
        start.wait(timeout=5)
        try:
            store = Checkout(tmp_path / "branch", **options)
            store.initialize(BASE)
            return branch
        except WorkspaceError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [b for b in pool.map(initialize, ["branch-a", "branch-b"]) if b]
    assert len(winners) == 1
    scope = OPTIONS["scope"][:-1] + tuple(winners)
    reopened = Checkout(tmp_path / "branch", **dict(OPTIONS, scope=scope))
    assert reopened.read(dict(OP, intent=dict(OP["intent"], branch_id=winners[0]))) == BASE


def test_failed_replace_leaves_no_published_change(checkout, monkeypatch):
    def interrupt(*args, **kwargs):
        raise OSError("simulated storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(WorkspaceError):
            checkout.compare_and_set(OP, tree_digest(BASE), ONE)
    reopened = Checkout(checkout.root, **OPTIONS)
    assert reopened.read(OP) == BASE
    for key in (None, tree_digest(ONE)):
        with pytest.raises(WorkspaceError):
            reopened.read_tree(OP, key)
    assert reopened.compare_and_set(OP, tree_digest(BASE), ONE)


def test_scope_is_pinned_on_disk_and_on_every_operation(checkout):
    for key in ("project_id", "environment_id", "generation", "service_id", "task_id", "branch_id"):
        op = dict(OP, intent=dict(OP["intent"]))
        (op["intent"] if key in op["intent"] else op)[key] = 4 if key == "generation" else "other"
        with pytest.raises(WorkspaceError):
            checkout.read(op)
    for changed in (
        dict(repo="org/other"),
        dict(base_sha="b" * 40),
        dict(scope=checkout.scope[:-1] + ("other",)),
    ):
        with pytest.raises(WorkspaceError):
            Checkout(checkout.root, **(OPTIONS | changed)).initialize(BASE)


@pytest.mark.parametrize("damage", ["file", "directory", "hardlink", "rewrite", "state", "root"])
def test_never_follows_links_or_trusts_modified_bytes(checkout, tmp_path, damage):
    folder = checkout.root / tree_digest(BASE)
    path = folder / "README"
    if damage == "rewrite":
        path.chmod(0o600)
        path.write_bytes(b"tampered")
    else:
        path = {
            "directory": folder / "src",
            "state": checkout.root / ".relay-checkout.json",
            "root": checkout.root,
        }.get(damage, path)
        moved = path.rename(tmp_path / "moved")
        if damage == "hardlink":
            os.link(moved, path)
        else:
            path.symlink_to(moved)
    with pytest.raises(WorkspaceError):
        checkout.read(OP)


def test_never_changes_existing_user_checkout_or_public_root(tmp_path):
    user = tmp_path / "user"
    user.mkdir(mode=0o700)
    (user / "notes").write_text("untouched")
    with pytest.raises(WorkspaceError):
        Checkout(user, **OPTIONS).initialize(BASE)
    assert list(user.iterdir()) == [user / "notes"] and (user / "notes").read_text() == "untouched"
    public = tmp_path / "public"
    public.mkdir()
    public.chmod(0o755)
    with pytest.raises(WorkspaceError):
        Checkout(public, **OPTIONS).initialize(BASE)


def test_resume_advances_generation_without_reinitializing_branch(checkout):
    checkout.compare_and_set(OP, tree_digest(BASE), ONE)
    next_op = dict(OP, generation=6, id="fresh")
    new_scope = (*OPTIONS["scope"][:2], 6, *OPTIONS["scope"][3:])
    new = Checkout(checkout.root, **(OPTIONS | {"scope": new_scope}))
    with pytest.raises(WorkspaceError):
        new.resume(next_op, tree_digest(ONE))
    assert checkout.read(OP) == ONE
    new.resume(next_op, tree_digest(BASE))
    assert new.read(next_op) == ONE
    assert new.base_files(next_op) == BASE
    with pytest.raises(WorkspaceError):
        checkout.resume(OP, tree_digest(BASE))
    with pytest.raises(WorkspaceError):
        checkout.compare_and_set(dict(OP, id="stale"), tree_digest(ONE), TWO)
