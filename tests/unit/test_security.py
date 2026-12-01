from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from zerogravity.cli import app
from zerogravity.parsers.base import Dependency, DependencyType, Ecosystem, ProjectManifest
from zerogravity.security.models import VulnerabilitySeverity
from zerogravity.security.osv_client import OSVClient
from zerogravity.security.scanner import scan_vulnerabilities

runner = CliRunner()


def test_osv_query_batch_mock(tmp_path: Path):
    """Test OSV.dev batch query and vulnerability advisory parsing with real-shape fixtures."""
    fixtures_dir = Path(__file__).resolve().parent.parent / "data" / "osv"
    stub_data = json.loads((fixtures_dir / "querybatch_stub.json").read_text(encoding="utf-8"))
    full_data = json.loads((fixtures_dir / "vuln_ghsa_p6mc.json").read_text(encoding="utf-8"))

    client = OSVClient(cache_file=tmp_path / "osv_cache.json")

    queries = [
        {"package": {"name": "lodash", "ecosystem": "npm"}, "version": "4.17.15"},
    ]

    def fake_urlopen(req, *args, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        mock_resp = MagicMock()
        mock_resp.status = 200
        if "querybatch" in url:
            mock_resp.read.return_value = json.dumps(stub_data).encode("utf-8")
        else:
            mock_resp.read.return_value = json.dumps(full_data).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        results = client.query_batch(queries)
        assert len(results) == 1
        assert len(results[0]) == 1
        assert results[0][0]["id"] == "GHSA-p6mc-m468-83gw"
        assert results[0][0]["summary"] == "Prototype Pollution in lodash"


def test_vulnerable_fixture_surfaces_advisory(tmp_path: Path):
    """A known-vulnerable dependency version surfaces the advisory, CVE, and severity."""
    client = OSVClient(cache_file=tmp_path / "osv_cache.json")

    manifest = ProjectManifest(
        project_path=tmp_path / "app",
        project_name="vulnerable-app",
        ecosystem=Ecosystem.NODE,
        dependencies=[
            Dependency(name="lodash", version_spec="4.17.15", resolved_version="4.17.15", dep_type=DependencyType.PRODUCTION),
            Dependency(name="express", version_spec="4.18.2", resolved_version="4.18.2", dep_type=DependencyType.PRODUCTION),
        ],
    )

    mock_osv_results = [
        [
            {
                "id": "GHSA-p6mc-m468-83gw",
                "summary": "Prototype Pollution in lodash",
                "aliases": ["CVE-2020-8203"],
                "database_specific": {"severity": "HIGH"},
            }
        ],
        [],  # express has no vulnerabilities in mock
    ]

    with patch.object(client, "query_batch", return_value=mock_osv_results):
        report = scan_vulnerabilities([manifest], osv_client=client)

    assert report.total_vulnerabilities == 1
    assert report.high_count == 1
    assert report.critical_count == 0
    assert report.scanned_packages == 2

    advisory = report.advisories[0]
    assert advisory.package_name == "lodash"
    assert advisory.installed_version == "4.17.15"
    assert advisory.id == "GHSA-p6mc-m468-83gw"
    assert advisory.cve_id == "CVE-2020-8203"
    assert advisory.severity == VulnerabilitySeverity.HIGH
    assert "Prototype Pollution" in advisory.summary


def test_osv_network_failure_degrades_gracefully(tmp_path: Path):
    """Network connection errors or HTTP 500 degrade gracefully without crashing."""
    client = OSVClient(cache_file=tmp_path / "osv_cache.json")

    # 1. HTTP 500 error
    import email.message
    with patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("url", 500, "Server Error", email.message.Message(), io.BytesIO(b""))):
        results = client.query_batch([{"package": {"name": "requests", "ecosystem": "PyPI"}, "version": "2.20.0"}])
        assert results == [[]]

    # 2. Network connection error
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Network unreachable")):
        manifest = ProjectManifest(
            project_path=tmp_path / "app",
            project_name="app",
            ecosystem=Ecosystem.PYTHON,
            dependencies=[
                Dependency(name="jinja2", version_spec="2.11.2", resolved_version="2.11.2", dep_type=DependencyType.PRODUCTION),
            ],
        )
        report = scan_vulnerabilities([manifest], osv_client=client)
        assert report.total_vulnerabilities == 0
        assert report.scanned_packages == 1


def test_osv_offline_mode(tmp_path: Path):
    """With offline=True, OSVClient makes zero network requests."""
    client = OSVClient(cache_file=tmp_path / "osv_cache.json")

    with patch("urllib.request.urlopen") as mock_urlopen:
        results = client.query_batch(
            [{"package": {"name": "lodash", "ecosystem": "npm"}, "version": "4.17.15"}],
            offline=True,
        )
        assert results == [[]]
        mock_urlopen.assert_not_called()


def test_cli_audit_security_command(tmp_path: Path):
    """Test zg audit-security in table and json formats."""
    proj = tmp_path / "sec_app"
    proj.mkdir()
    (proj / "package.json").write_text('{"name": "sec-app", "dependencies": {"lodash": "4.17.15"}}')

    # Table format with --offline
    result_table = runner.invoke(app, ["audit-security", str(proj), "--offline"])
    assert result_table.exit_code == 0
    assert "Security Vulnerability Audit" in result_table.stdout

    # JSON format with --offline
    result_json = runner.invoke(app, ["audit-security", str(proj), "--offline", "--format", "json"])
    assert result_json.exit_code == 0
    assert '"summary"' in result_json.stdout
    assert '"advisories"' in result_json.stdout


def test_cli_scan_with_security_summary(node_project_path: Path):
    """Test zg scan displays security summary."""
    result = runner.invoke(app, ["scan", str(node_project_path), "--offline", "--no-history"])
    assert result.exit_code == 0
    assert "Security Advisories" in result.stdout or "vulnerabilities found" in result.stdout or "scanned packages" in result.stdout


def test_osv_failures_never_cached_and_keep_incomplete(tmp_path: Path, node_project_path: Path, monkeypatch):
    """Two consecutive failing OSV runs both report INCOMPLETE, exit 2 under --fail-on, and cache nothing."""
    zg_home = tmp_path / "zg_home"
    monkeypatch.setenv("ZEROGRAVITY_HOME", str(zg_home))

    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Network unreachable")):
        r1 = runner.invoke(app, ["audit-security", str(node_project_path), "--fail-on", "high"])
        assert r1.exit_code == 2
        assert "INCOMPLETE" in r1.stdout

        r2 = runner.invoke(app, ["audit-security", str(node_project_path), "--fail-on", "high"])
        assert r2.exit_code == 2
        assert "INCOMPLETE" in r2.stdout

    cache_file = zg_home / "osv_cache.json"
    if cache_file.exists():
        cache_data = json.loads(cache_file.read_text(encoding="utf-8"))
        for key in ("npm:express:4.18.2", "npm:lodash:4.17.21", "npm:axios:1.6.2"):
            assert key not in cache_data


def test_osv_partial_hydration_failure_not_cached(tmp_path: Path):
    """When querybatch succeeds but hydration fails for one query, only the fully succeeded query is cached."""
    fixtures_dir = Path(__file__).resolve().parent.parent / "data" / "osv"
    stub_data = json.loads((fixtures_dir / "querybatch_stub.json").read_text(encoding="utf-8"))
    cache_file = tmp_path / "osv_cache.json"
    client = OSVClient(cache_file=cache_file)

    queries = [
        {"package": {"name": "lodash", "ecosystem": "npm"}, "version": "4.17.15"},
        {"package": {"name": "express", "ecosystem": "npm"}, "version": "4.18.2"},
    ]

    def fake_urlopen(req, *args, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "querybatch" in url:
            mock_resp = MagicMock()
            mock_resp.status = 200
            payload = {"results": [stub_data["results"][0], {"vulns": []}]}
            mock_resp.read.return_value = json.dumps(payload).encode("utf-8")
            mock_resp.__enter__.return_value = mock_resp
            return mock_resp
        raise urllib.error.URLError("Hydration unreachable")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        client.query_batch(queries)

    assert client.complete is False
    cache_data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "npm:lodash:4.17.15" not in cache_data
    assert "npm:express:4.18.2" in cache_data
    assert cache_data["npm:express:4.18.2"]["vulns"] == []


def test_osv_genuine_empty_vulns_cached_and_reused_offline(tmp_path: Path):
    """A genuine empty-vulns success IS cached and reused offline."""
    cache_file = tmp_path / "osv_cache.json"
    client = OSVClient(cache_file=cache_file)
    queries = [{"package": {"name": "express", "ecosystem": "npm"}, "version": "4.18.2"}]

    def fake_urlopen(req, *args, **kwargs):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = json.dumps({"results": [{"vulns": []}]}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res1 = client.query_batch(queries)
        assert res1 == [[]]
        assert client.complete is True

    cache_data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "npm:express:4.18.2" in cache_data
    assert cache_data["npm:express:4.18.2"]["vulns"] == []

    offline_client = OSVClient(cache_file=cache_file)
    with patch("urllib.request.urlopen") as mock_urlopen:
        res2 = offline_client.query_batch(queries, offline=True)
        assert res2 == [[]]
        mock_urlopen.assert_not_called()
