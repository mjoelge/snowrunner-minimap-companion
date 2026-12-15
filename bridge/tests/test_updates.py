import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trailnav import update_info
from trailnav.api.server import create_app
from trailnav.telemetry.mock import MockProvider

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packaging" / "windows"))
import updates  # noqa: E402

LOCAL = {"host": "127.0.0.1:8765"}


@pytest.fixture(autouse=True)
def reset():
    update_info.available = None
    yield
    update_info.available = None


def test_update_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    app = create_app(MockProvider(level="mock_level"), {}, 8765, lan=False)
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        assert c.get("/api/v1/update", headers=LOCAL).json() == {"available": None}
        update_info.set_available("v9.9.9", "https://github.com/x/y/releases/tag/v9.9.9")
        assert c.get("/api/v1/update", headers=LOCAL).json()["available"]["tag"] == "v9.9.9"


def release(tag):
    return {"tag_name": tag, "assets": [{"name": updates.ASSET, "state": "uploaded", "digest": "sha256:" + "0" * 64,
                                         "browser_download_url": "https://github.com/x/y"}]}


def frozen(monkeypatch, tmp_path, build):
    (tmp_path / "release-version.txt").write_text(build)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)


def test_check_reports_newer(monkeypatch, tmp_path):
    frozen(monkeypatch, tmp_path, "v0.1.8")
    monkeypatch.setattr(updates, "fetch_latest", lambda: release("v0.1.9"))
    assert updates.check(False, []) is False                 # not installing, only reporting
    assert update_info.available["tag"] == "v0.1.9"


def test_check_quiet_when_current_or_offline(monkeypatch, tmp_path):
    frozen(monkeypatch, tmp_path, "v0.1.8")
    monkeypatch.setattr(updates, "fetch_latest", lambda: release("v0.1.8"))
    updates.check(False, [])
    assert update_info.available is None

    def offline():
        raise OSError("no network")
    monkeypatch.setattr(updates, "fetch_latest", offline)
    assert updates.check(False, []) is False and update_info.available is None


def test_check_skipped_from_source(monkeypatch):
    monkeypatch.setattr(updates, "fetch_latest", lambda: pytest.fail("must not call GitHub from a source checkout"))
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert updates.check(False, []) is False


def test_download_refuses_other_hosts(tmp_path):
    with pytest.raises(RuntimeError):
        updates.download("https://example.com/evil.zip", tmp_path / "a.zip")


def test_prune_keeps_the_two_newest(tmp_path):
    for name in ("v0.1.2", "v0.1.10", "v0.1.9", "v0.1.8", "notes"):
        (tmp_path / name).mkdir()
    updates.prune(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes", "v0.1.10", "v0.1.9"]


def test_satellite_endpoint_without_downloads(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    app = create_app(MockProvider(level="mock_level"), {}, 8765, lan=False)
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        assert c.get("/api/v1/satellite", headers=LOCAL).json()["state"] == "disabled"
        r = c.post("/api/v1/satellite/download", headers={**LOCAL, "origin": "http://127.0.0.1:8765"})
        assert r.status_code == 409


def test_version_shown_to_the_app(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAILNAV_HOME", str(tmp_path))
    assert update_info.app_version() == "dev"                       # from source
    (tmp_path / "release-version.txt").write_text("v0.1.10")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert update_info.app_version() == "v0.1.10"
    (tmp_path / "release-version.txt").write_text("development")    # a manual (untagged) CI build
    assert update_info.app_version() == "dev"
    monkeypatch.setattr(sys, "frozen", False)
    app = create_app(MockProvider(level="mock_level"), {}, 8765, lan=False)
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        assert c.get("/api/v1/health", headers=LOCAL).json()["version"] == "dev"


def test_https_trusts_the_bundled_ca_list(monkeypatch):
    """Without the system's CA certificates (the packaged Linux app on non-Ubuntu systems), certifi's still count."""
    import ssl
    from trailnav import net
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda self, purpose=None: None)
    monkeypatch.setattr(net, "_context", None)
    assert net.ssl_context().cert_store_stats()["x509_ca"] > 50
    monkeypatch.setattr(net, "_context", None)
