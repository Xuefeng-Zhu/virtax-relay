"""Offline image resolution with real Builder cache checks and small content-addressed fixtures."""

import json
from types import SimpleNamespace

import pytest

from scripts.hub_orders import PROJECT
from scripts.hub_virtax_images import PLATFORM, data_config, resolve_images
from server import hub_build as build
from server.hub_build import BuildError, build_key, digest
from server.hub_build_local import BINARY, WHEELS, Builder, recipe, sha

IMAGE = "application/vnd.oci.image.manifest.v1+json"
INDEX = "application/vnd.oci.image.index.v1+json"
CONFIG = "application/vnd.oci.image.config.v1+json"
WORKER = json.loads((PROJECT / "worker/v17.json").read_text())


def raw(**fields):
    return json.dumps(fields).encode()


def descriptor(data, media):
    return dict(mediaType=media, size=len(data), digest="sha256:" + sha(data))


def manifest(name):
    return raw(
        schemaVersion=2,
        mediaType=IMAGE,
        config=descriptor(raw(name=name), CONFIG),
        layers=[descriptor(name.encode(), "application/vnd.oci.image.layer.v1.tar")],
    )


def index(child, *, arch="amd64", copies=1, **change):
    item = descriptor(child, IMAGE) | {"platform": dict(os="linux", architecture=arch)} | change
    other = descriptor(b"other", IMAGE) | {"platform": dict(os="linux", architecture="arm64")}
    return raw(schemaVersion=2, mediaType=INDEX, manifests=[other, *([item] * copies)])


def test_resolve_docker_single_manifest_and_require_exact_bytes():
    cfg = descriptor(b"pg-config", "application/vnd.docker.container.image.v1+json")
    single = raw(
        schemaVersion=2,
        mediaType="application/vnd.docker.distribution.manifest.v2+json",
        config=cfg,
        layers=[descriptor(b"pg", "application/vnd.docker.image.rootfs.diff.tar.gzip")],
    )
    ref = "postgres@sha256:" + sha(single)
    assert data_config(ref, single, single) == cfg["digest"]
    with pytest.raises(BuildError, match="Single image"):
        data_config(ref, single, single + b" ")
    with pytest.raises(BuildError, match="digest"):
        data_config(ref, single + b" ", single + b" ")


@pytest.mark.parametrize(
    "change",
    [
        {"copies": 2},
        {"arch": "arm64"},
        {"platform": dict(os="windows", architecture="amd64")},
        {"size": 1},
        {"mediaType": INDEX},
        {"digest": "sha256:" + sha(b"another child")},
    ],
)
def test_index_requires_exactly_one_matching_child(change):
    selected = manifest("redis")
    original = index(selected, **change)
    with pytest.raises(BuildError):
        data_config("redis@sha256:" + sha(original), original, selected)


@pytest.mark.parametrize("field,value", [("digest", "latest"), ("size", False), ("mediaType", IMAGE)])
def test_config_descriptor_is_not_a_tag_or_manifest(field, value):
    doc = json.loads(manifest("pg"))
    doc["config"][field] = value
    original = raw(**doc)
    with pytest.raises(BuildError, match="config descriptor"):
        data_config("postgres@sha256:" + sha(original), original, original)


def test_duplicate_manifest_field_has_no_authoritative_digest():
    ambiguous = b'{"schemaVersion":1,' + manifest("pg")[1:]
    with pytest.raises(BuildError, match="Ambiguous"):
        data_config("postgres@sha256:" + sha(ambiguous), ambiguous, ambiguous)


@pytest.fixture
def base(tmp_path, monkeypatch):
    # Use the production cache reader without invoking Builder's Docker discovery.
    compiler = Builder.__new__(Builder)
    compiler.platform = PLATFORM
    compiler.root = tmp_path
    compiler.layout = tmp_path / "oci"
    blobs = compiler.layout / "blobs" / "sha256"
    blobs.mkdir(parents=True)

    def store(data, media):
        (blobs / sha(data)).write_bytes(data)
        return descriptor(data, media)

    def prepare(*, arch="amd64", source_name="api", project="northwind", alias=False):
        refs, proofs, configs = [], {}, {}
        commits = dict(sid1="1" * 40, sid2="1" * 40, sid3="2" * 40)
        for name in ("api", "web"):
            config = store(
                raw(
                    os="linux",
                    architecture=arch,
                    config=dict(User="65534", Cmd=["python", "-B", "-u", name + ".py"]),
                ),
                CONFIG,
            )
            layer = store(name.encode(), "application/vnd.oci.image.layer.v1.tar")
            image = store(raw(mediaType=IMAGE, schemaVersion=2, config=config, layers=[layer]), IMAGE)
            source = (
                build.source_for(source_name, project, 1, 1)
                if name == "api"
                else build.source_for("web", "northwind", 1, 1)
            )
            inputs = dict(
                source=source,
                commit=commits["sid1" if name == "api" else "sid3"],
                platform=PLATFORM,
                tree_sha256=digest(name),
                recipe_sha256=sha(recipe(name)),
                dependencies=WHEELS | {"psycopg-binary/3.3.3": BINARY[PLATFORM]}
                if name == "api"
                else {},
            )
            key = build_key(**inputs)
            (tmp_path / (key + ".json")).write_bytes(
                raw(key=key, inputs=inputs, image=image, exit_code=0, base=build.BASE)
            )
            annotation = {"org.opencontainers.image.ref.name": source["service"] + "-" + key}
            refs.append(image | {"annotations": annotation})
            proofs[name] = dict(key=key, tree=inputs["tree_sha256"], image=image["digest"])
            configs[name] = config["digest"]
        (compiler.layout / "index.json").write_bytes(raw(manifests=refs, schemaVersion=2))

        static = {}
        for role, repo in (("pg", "postgres"), ("redis", "redis")):
            child = manifest("postgres" if alias else repo)
            original = index(child) if role == "pg" else child
            ref = repo + "@sha256:" + sha(original)
            # Only the synthetic test records are pinned here. No registry traffic.
            monkeypatch.setattr(build, role.upper(), ref)
            static[ref] = original, child
            configs[role] = json.loads(child)["config"]["digest"]
        images = {name: proof["image"] for name, proof in proofs.items()}
        images["worker"] = "northwind/worker@" + WORKER["amd64"]["manifest"]
        configs.update(worker=WORKER["amd64"]["config"], cron=configs["api"])
        plan = dict(
            operation_id="op_1",
            digest=digest("intent"),
            generation=1,
            source_commits=commits,
            builds=proofs,
            release=build.revision(build.northwind_services(images, 42)),
        )
        return SimpleNamespace(
            compiler=compiler, plan=plan, static=static, expected=configs, blobs=blobs
        )

    return prepare


def test_resolve_all_six_configs_including_shared_cron_and_pinned_worker(base):
    case = base()
    ids = resolve_images(case.compiler, case.plan, case.static)
    assert ids == case.expected
    assert ids["api"] == ids["cron"] != case.plan["builds"]["api"]["image"]
    assert ids["worker"] != WORKER["arm64"]["config"]


def test_only_cron_can_reuse_another_services_image(base):
    case = base(alias=True)
    with pytest.raises(BuildError, match="share"):
        resolve_images(case.compiler, case.plan, case.static)


@pytest.mark.parametrize("change", [dict(arch="arm64"), dict(source_name="web"), dict(project="other")])
def test_reject_valid_compiler_record_bound_to_wrong_inputs(base, change):
    case = base(**change)
    with pytest.raises(BuildError):
        resolve_images(case.compiler, case.plan, case.static)


@pytest.mark.parametrize(
    "fault",
    ["commit", "cron", "key", "tree", "manifest", "layer", "profile", "worker", "static", "platform"],
)
def test_reject_substitution_even_with_rehashed_release(base, fault):
    case = base()
    plan = case.plan
    api = plan["builds"]["api"]
    services = plan["release"]["services"]
    if fault == "commit":
        plan["source_commits"]["sid2"] = "2" * 40
    elif fault == "cron":
        services["cron"]["image"] = services["web"]["image"]
    elif fault == "key":
        api["key"] = plan["builds"]["web"]["key"]
    elif fault == "tree":
        api["tree"] = digest("different")
    elif fault == "manifest":
        api["image"] = services["api"]["image"] = services["cron"]["image"] = case.expected["api"]
    elif fault == "layer":
        (case.blobs / sha(b"web")).write_bytes(b"bad")
    elif fault == "profile":
        services["cron"]["config_refs"]["API_VERSION"] = "config://api-version/42"
    elif fault == "worker":
        services["worker"]["image"] = "northwind/worker@" + WORKER["arm64"]["manifest"]
    elif fault == "static":
        case.static[build.PG] = case.static[build.REDIS]
    elif fault == "platform":
        case.compiler.platform = "linux/arm64"
    plan["release"] = build.revision(services)
    with pytest.raises(BuildError):
        resolve_images(case.compiler, plan, case.static)
