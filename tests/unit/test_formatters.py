from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from typer.testing import CliRunner

from zerogravity.cli import app
from zerogravity.formatters.junit import format_junit
from zerogravity.formatters.sarif import SARIF_SCHEMA_URI, SARIF_VERSION, format_sarif
from zerogravity.parsers.base import Ecosystem
from zerogravity.resolver.models import Issue, IssueCategory, ResolutionReport, Severity
from zerogravity.security.models import (
    SecurityReport,
    VulnerabilityAdvisory,
    VulnerabilitySeverity,
)
from zerogravity.time import utc_now

runner = CliRunner()


def test_sarif_formatter_structure_and_schema(tmp_path: Path):
    """Verify SARIF output conforms to OASIS SARIF 2.1.0 schema and uses %SRCROOT%-relative manifest/lockfile paths."""
    import jsonschema

    from zerogravity.parsers.base import ProjectManifest

    repo_root = tmp_path / "repo"
    pkg_dir = repo_root / "packages" / "project-a"
    manifest_file = pkg_dir / "package.json"
    lockfile = pkg_dir / "package-lock.json"

    manifests = [
        ProjectManifest(
            project_path=pkg_dir,
            project_name="project-a",
            ecosystem=Ecosystem.NODE,
            manifest_files=[manifest_file],
            lockfile_present=True,
            lockfile_path=lockfile,
        )
    ]

    issue = Issue(
        severity=Severity.ERROR,
        category=IssueCategory.ENGINE_CONSTRAINT_VIOLATION,
        message="Node 16.0.0 required but 14.0.0 installed.",
        source_project=str(pkg_dir),
        affected_binary="node",
        expected=">=16.0.0",
        actual="14.0.0",
        remediation="Upgrade Node.js.",
    )
    report = ResolutionReport(
        issues=[issue],
        scanned_projects=1,
        scanned_binaries=5,
        timestamp=utc_now(),
    )

    advisory = VulnerabilityAdvisory(
        id="GHSA-p6mc-m468-83gw",
        cve_id="CVE-2020-8203",
        package_name="lodash",
        installed_version="4.17.15",
        ecosystem=Ecosystem.NODE,
        summary="Prototype Pollution in lodash",
        details="A prototype pollution vulnerability exists in lodash.",
        severity=VulnerabilitySeverity.HIGH,
        project_path=pkg_dir,
        project_name="project-a",
    )
    security_report = SecurityReport(advisories=[advisory], scanned_packages=10)

    sarif_str = format_sarif(
        report,
        security_report=security_report,
        manifests=manifests,
        sarif_root=repo_root,
    )
    doc = json.loads(sarif_str)

    # Root validation
    assert doc["$schema"] == SARIF_SCHEMA_URI
    assert doc["version"] == SARIF_VERSION
    assert len(doc["runs"]) == 1

    run = doc["runs"][0]
    assert "%SRCROOT%" in run["originalUriBaseIds"]
    assert run["originalUriBaseIds"]["%SRCROOT%"]["uri"].endswith("/")

    driver = run["tool"]["driver"]
    assert driver["name"] == "ZeroGravity"
    assert len(driver["rules"]) >= 2

    results = run["results"]
    assert len(results) == 2

    issue_loc = results[0]["locations"][0]["physicalLocation"]
    assert issue_loc["artifactLocation"]["uri"] == "packages/project-a/package.json"
    assert issue_loc["artifactLocation"]["uriBaseId"] == "%SRCROOT%"
    assert issue_loc["region"]["startLine"] == 1

    sec_loc = results[1]["locations"][0]["physicalLocation"]
    assert sec_loc["artifactLocation"]["uri"] == "packages/project-a/package-lock.json"
    assert sec_loc["artifactLocation"]["uriBaseId"] == "%SRCROOT%"
    assert sec_loc["region"]["startLine"] == 1

    schema_path = Path(__file__).parent.parent / "test_fixtures" / "sarif-schema-2.1.0.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=doc, schema=schema)


def test_sarif_schema_valid_across_scan_modes(tmp_path: Path):
    """Schema validation passes for empty, conflicts-only, security-only, and incomplete scans."""
    import jsonschema

    from zerogravity.parsers.base import ProjectManifest

    schema_path = Path(__file__).parent.parent / "test_fixtures" / "sarif-schema-2.1.0.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    repo_root = tmp_path / "repo"
    pkg_dir = repo_root / "app"
    manifests = [
        ProjectManifest(
            project_path=pkg_dir,
            project_name="app",
            ecosystem=Ecosystem.NODE,
            manifest_files=[pkg_dir / "package.json"],
        )
    ]

    # 1. Empty scan
    empty_doc = json.loads(
        format_sarif(
            ResolutionReport(issues=[], scanned_projects=1, scanned_binaries=0, timestamp=utc_now()),
            security_report=SecurityReport(advisories=[], scanned_packages=0),
            manifests=manifests,
            sarif_root=repo_root,
        )
    )
    jsonschema.validate(instance=empty_doc, schema=schema)
    assert empty_doc["runs"][0]["results"] == []

    # 2. Conflicts-only scan (including result with no specific project -> falls back to first manifest)
    conflict_issue = Issue(
        severity=Severity.WARNING,
        category=IssueCategory.CROSS_PROJECT_CONFLICT,
        message="Conflicting node versions.",
        source_project="",
        affected_binary="node",
        expected=">=18",
        actual="16",
        remediation="Align node versions.",
    )
    conflicts_doc = json.loads(
        format_sarif(
            ResolutionReport(issues=[conflict_issue], scanned_projects=1, scanned_binaries=1, timestamp=utc_now()),
            manifests=manifests,
            sarif_root=repo_root,
        )
    )
    jsonschema.validate(instance=conflicts_doc, schema=schema)
    assert conflicts_doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "app/package.json"

    # 3. Security-only scan
    advisory = VulnerabilityAdvisory(
        id="GHSA-p6mc-m468-83gw",
        cve_id="CVE-2020-8203",
        package_name="lodash",
        installed_version="4.17.15",
        ecosystem=Ecosystem.NODE,
        summary="Prototype Pollution",
        details="Details",
        severity=VulnerabilitySeverity.CRITICAL,
        project_path=pkg_dir,
        project_name="app",
    )
    sec_doc = json.loads(
        format_sarif(
            ResolutionReport(issues=[], scanned_projects=1, scanned_binaries=0, timestamp=utc_now()),
            security_report=SecurityReport(advisories=[advisory], scanned_packages=1),
            manifests=manifests,
            sarif_root=repo_root,
        )
    )
    jsonschema.validate(instance=sec_doc, schema=schema)
    assert sec_doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "app/package.json"

    # 4. Incomplete scan
    incomplete_doc = json.loads(
        format_sarif(
            ResolutionReport(issues=[], scanned_projects=1, scanned_binaries=0, timestamp=utc_now()),
            security_report=SecurityReport(
                advisories=[],
                scanned_packages=1,
                complete=False,
                errors=["OSV batch query failed"],
            ),
            manifests=manifests,
            sarif_root=repo_root,
        )
    )
    jsonschema.validate(instance=incomplete_doc, schema=schema)
    assert incomplete_doc["runs"][0]["invocations"][0]["executionSuccessful"] is False


def test_sarif_paths_relative_and_forward_slashes_windows():
    """SARIF artifact URIs are relative and use forward slashes even for Windows-style paths."""
    from pathlib import PureWindowsPath

    from zerogravity.parsers.base import ProjectManifest

    win_root = PureWindowsPath(r"C:\Users\dev\my-repo")
    win_pkg = win_root / "services" / "api"
    manifests = [
        ProjectManifest(
            project_path=win_pkg,  # type: ignore[arg-type]
            project_name="api",
            ecosystem=Ecosystem.PYTHON,
            manifest_files=[win_pkg / "pyproject.toml"],  # type: ignore[list-item]
            lockfile_present=True,
            lockfile_path=win_pkg / "poetry.lock",  # type: ignore[arg-type]
        )
    ]
    issue = Issue(
        severity=Severity.ERROR,
        category=IssueCategory.ENGINE_CONSTRAINT_VIOLATION,
        message="Python 3.12 required.",
        source_project=str(win_pkg),
        affected_binary="python",
        expected=">=3.12",
        actual="3.11",
        remediation="Upgrade Python.",
    )
    doc = json.loads(
        format_sarif(
            ResolutionReport(issues=[issue], scanned_projects=1, scanned_binaries=1, timestamp=utc_now()),
            manifests=manifests,
            sarif_root=win_root,  # type: ignore[arg-type]
        )
    )
    loc = doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]
    assert loc["uri"] == "services/api/pyproject.toml"
    assert "\\" not in loc["uri"]
    assert not loc["uri"].startswith("/")
    assert loc["uriBaseId"] == "%SRCROOT%"


def test_junit_formatter_structure_and_xml_parsing():
    """Verify JUnit XML output is well-formed XML and contains testsuites/testcases."""
    issue_warn = Issue(
        severity=Severity.WARNING,
        category=IssueCategory.MISSING_SYSTEM_DEP,
        message="Package requires openssl.",
        source_project="/tmp/proj",
        affected_binary="openssl",
        expected="installed",
        actual="missing",
        remediation="Install openssl.",
    )
    report = ResolutionReport(
        issues=[issue_warn],
        scanned_projects=1,
        scanned_binaries=5,
        timestamp=utc_now(),
    )

    advisory = VulnerabilityAdvisory(
        id="GHSA-1234",
        cve_id="CVE-2021-9999",
        package_name="requests",
        installed_version="2.20.0",
        ecosystem=Ecosystem.PYTHON,
        summary="Security issue in requests",
        details="Details here.",
        severity=VulnerabilitySeverity.CRITICAL,
        project_path=Path("/tmp/proj"),
        project_name="proj",
    )
    sec_report = SecurityReport(advisories=[advisory], scanned_packages=5)

    junit_xml = format_junit(report, security_report=sec_report)

    # Must be parseable XML
    root = ET.fromstring(junit_xml)
    assert root.tag == "testsuites"
    assert root.attrib["name"] == "ZeroGravity"
    assert int(root.attrib["tests"]) >= 2
    assert int(root.attrib["failures"]) >= 1
    assert int(root.attrib["errors"]) >= 1

    suites = {s.attrib["name"]: s for s in root.findall("testsuite")}
    assert "DependencyAudit" in suites
    assert "SecurityAudit" in suites


def test_cli_scan_format_sarif(node_project_path: Path):
    """Test zg scan --format sarif outputs valid SARIF JSON."""
    result = runner.invoke(app, ["scan", str(node_project_path), "--format", "sarif", "--offline", "--no-history"])
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["version"] == "2.1.0"
    assert doc["runs"][0]["tool"]["driver"]["name"] == "ZeroGravity"


def test_cli_scan_format_junit(node_project_path: Path):
    """Test zg scan --format junit outputs valid JUnit XML."""
    result = runner.invoke(app, ["scan", str(node_project_path), "--format", "junit", "--offline", "--no-history"])
    assert result.exit_code == 0
    root = ET.fromstring(result.stdout)
    assert root.tag == "testsuites"
    assert root.attrib["name"] == "ZeroGravity"


def test_cli_scan_existing_formats_untouched(node_project_path: Path):
    """Ensure existing json and table output formats continue to work identically."""
    # 1. JSON mode
    res_json = runner.invoke(app, ["scan", str(node_project_path), "--format", "json", "--offline", "--no-history"])
    assert res_json.exit_code == 0
    assert '"manifests"' in res_json.stdout
    assert '"summary"' in res_json.stdout

    # 2. Table mode
    res_table = runner.invoke(app, ["scan", str(node_project_path), "--format", "table", "--offline", "--no-history"])
    assert res_table.exit_code == 0
    assert "Project Manifests" in res_table.stdout
