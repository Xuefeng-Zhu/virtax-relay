import pytest
from server import flow_source as f

@pytest.mark.parametrize("root,path,has_src", [
    ("", "app/page.tsx", False), ("", "pages/index.js", False), ("", "app/page.jsx", False),
    ("web/", "web/app/page.tsx", False), ("web/", "web/src/pages/index.js", True),
    ("", "src/app/page.jsx", True), ("web/", "web/src/app/page.tsx", True),
])
def test_entry_allowed(root, path, has_src):
    assert f.entry(root, {path: ""}) == (path, has_src)

@pytest.mark.parametrize("root,path", [("", "app/page.tsx"), ("web/", "web/src/app/page.jsx")])
@pytest.mark.parametrize("ext", ["tsx", "jsx", "js"])
def test_require_layout_ok(root, path, ext):
    d = path.rsplit("/", 1)[0]
    f.require_layout({"root": root, "files": {path: "", f"{d}/layout.{ext}": ""}})

@pytest.mark.parametrize("files", [
    {"app/page.tsx": "", "pages/index.js": ""}, {"app/page.tsx": "", "app/page.jsx": ""},
    {"pages/index.js":"","pages/api/hello.js":""},
])
def test_entry_denied(files):
    with pytest.raises(ValueError): f.entry("", files)

@pytest.mark.parametrize("files", [
    {"app/page.tsx": ""},
    {"app/page.tsx": "", "app/layout.tsx": "", "app/layout.js": ""},
    { "app/page.tsx": "", "pages/index.js": "" },
])
def test_require_layout_denied(files):
    with pytest.raises(ValueError): f.require_layout({"root": "", "files": files})

def test_check_source_gssp_denied():
    with pytest.raises(ValueError): f._check_source("pages/index.js", "getServerSideProps", (), ())

