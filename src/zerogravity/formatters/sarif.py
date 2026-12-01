"""
SARIF 2.1.0 Formatter for GitHub Code Scanning and OASIS compliance.
"""

from __future__ import annotations

import json
import os
import posixpath
import subprocess
from pathlib import Path, PureWindowsPath
from typing import Any

from zerogravity import __version__
from zerogravity.parsers.base import ProjectManifest
from zerogravity.resolver.models import IssueCategory, ResolutionReport, Severity
from zerogravity.security.models import SecurityReport, VulnerabilitySeverity

SARIF_SCHEMA_URI = "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json"
SARIF_VERSION = "2.1.0"

CATEGORY_TO_RULE_ID: dict[IssueCategory, str] = {
    IssueCategory.MISSING_SYSTEM_DEP: "ZG001",
    IssueCategory.ENGINE_CONSTRAINT_VIOLATION: "ZG002",
    IssueCategory.CROSS_PROJECT_CONFLICT: "ZG003",
    IssueCategory.LOCKFILE_MISSING: "ZG004",
    IssueCategory.MISSING_BINARY: "ZG005",
}

RULE_DEFINITIONS: dict[str, dict[str, Any]] = {
    "ZG001": {
        "id": "ZG001",
        "name": "MissingSystemDependency",
        "shortDescription": {"text": "A required system binary dependency is not installed on the host machine."},
        "fullDescription": {"text": "A required system binary dependency is not installed on the host machine."},
        "defaultConfiguration": {"level": "warning"},
        "helpUri": "https://github.com/Rioeio/ZeroGravity",
    },
    "ZG002": {
        "id": "ZG002",
        "name": "EngineConstraintViolation",
        "shortDescription": {"text": "Project engine constraint is not satisfied by the installed runtime version."},
        "fullDescription": {"text": "Project engine constraint is not satisfied by the installed runtime version."},
        "defaultConfiguration": {"level": "error"},
        "helpUri": "https://github.com/Rioeio/ZeroGravity",
    },
    "ZG003": {
        "id": "ZG003",
        "name": "CrossProjectConflict",
        "shortDescription": {"text": "Conflicting runtime engine requirements across concurrently scanned projects."},
        "fullDescription": {"text": "Conflicting runtime engine requirements across concurrently scanned projects."},
        "defaultConfiguration": {"level": "warning"},
        "helpUri": "https://github.com/Rioeio/ZeroGravity",
    },
    "ZG004": {
        "id": "ZG004",
        "name": "LockfileMissing",
        "shortDescription": {"text": "No package lockfile was found for reproducible dependency installation."},
        "fullDescription": {"text": "No package lockfile was found for reproducible dependency installation."},
        "defaultConfiguration": {"level": "note"},
        "helpUri": "https://github.com/Rioeio/ZeroGravity",
    },
    "ZG005": {
        "id": "ZG005",
        "name": "MissingBinary",
        "shortDescription": {"text": "A standard development binary is missing from PATH."},
        "fullDescription": {"text": "A standard development binary is missing from PATH."},
        "defaultConfiguration": {"level": "warning"},
        "helpUri": "https://github.com/Rioeio/ZeroGravity",
    },
    "ZG-SEC-CRITICAL": {
        "id": "ZG-SEC-CRITICAL",
        "name": "CriticalSecurityVulnerability",
        "shortDescription": {"text": "Critical severity security vulnerability detected in package dependency."},
        "fullDescription": {"text": "Critical severity security vulnerability detected in package dependency."},
        "defaultConfiguration": {"level": "error"},
        "helpUri": "https://osv.dev",
    },
    "ZG-SEC-HIGH": {
        "id": "ZG-SEC-HIGH",
        "name": "HighSecurityVulnerability",
        "shortDescription": {"text": "High severity security vulnerability detected in package dependency."},
        "fullDescription": {"text": "High severity security vulnerability detected in package dependency."},
        "defaultConfiguration": {"level": "error"},
        "helpUri": "https://osv.dev",
    },
    "ZG-SEC-MEDIUM": {
        "id": "ZG-SEC-MEDIUM",
        "name": "MediumSecurityVulnerability",
        "shortDescription": {"text": "Medium severity security vulnerability detected in package dependency."},
        "fullDescription": {"text": "Medium severity security vulnerability detected in package dependency."},
        "defaultConfiguration": {"level": "warning"},
        "helpUri": "https://osv.dev",
    },
    "ZG-SEC-LOW": {
        "id": "ZG-SEC-LOW",
        "name": "LowSecurityVulnerability",
        "shortDescription": {"text": "Low severity security vulnerability detected in package dependency."},
        "fullDescription": {"text": "Low severity security vulnerability detected in package dependency."},
        "defaultConfiguration": {"level": "note"},
        "helpUri": "https://osv.dev",
    },
}


def _severity_to_sarif_level(severity: Severity) -> str:
    """Map internal severity to SARIF level (error, warning, note)."""
    if severity == Severity.ERROR:
        return "error"
    elif severity == Severity.WARNING:
        return "warning"
    else:
        return "note"


def _vulnerability_severity_to_sarif(severity: VulnerabilitySeverity) -> tuple[str, str]:
    """Map security severity to (rule_id, sarif_level)."""
    if severity == VulnerabilitySeverity.CRITICAL:
        return "ZG-SEC-CRITICAL", "error"
    elif severity == VulnerabilitySeverity.HIGH:
        return "ZG-SEC-HIGH", "error"
    elif severity == VulnerabilitySeverity.MEDIUM:
        return "ZG-SEC-MEDIUM", "warning"
    else:
        return "ZG-SEC-LOW", "note"


def _is_windows_style_path(p: str | Path) -> bool:
    """Return True if p is a PureWindowsPath (not Path) or a Windows-formatted path string on POSIX."""
    if isinstance(p, PureWindowsPath) and not isinstance(p, Path):
        return True
    if os.name == "nt":
        return False
    s = str(p)
    return "\\" in s or (len(s) >= 2 and s[1] == ":" and s[0].isalpha())


def _resolve_sarif_root(
    sarif_root: Path | str | None,
    manifests: list[ProjectManifest] | None,
    report: ResolutionReport,
    security_report: SecurityReport | None,
) -> Path | PureWindowsPath:
    """Determine the %SRCROOT% directory for SARIF originalUriBaseIds."""
    if sarif_root is not None:
        if _is_windows_style_path(sarif_root):
            return PureWindowsPath(str(sarif_root))
        return Path(sarif_root).resolve()

    candidate: str | Path | None = None
    if manifests:
        candidate = manifests[0].project_path
    elif report.issues:
        for iss in report.issues:
            if iss.source_project:
                candidate = iss.source_project
                break
    if candidate is None and security_report and security_report.advisories:
        candidate = security_report.advisories[0].project_path

    if candidate is None:
        return Path.cwd().resolve()

    if _is_windows_style_path(candidate):
        return PureWindowsPath(str(candidate))

    cand_path = Path(candidate).resolve()
    search_dir = cand_path if cand_path.is_dir() else cand_path.parent
    if search_dir.exists():
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--show-toplevel"],
                cwd=str(search_dir),
                capture_output=True,
                text=True,
                timeout=2,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return Path(proc.stdout.strip()).resolve()
        except (OSError, subprocess.SubprocessError):
            pass
    return cand_path


def _root_to_uri(root: Path | PureWindowsPath) -> str:
    """Convert root path to a file:// URI ending with '/'."""
    if isinstance(root, PureWindowsPath):
        uri = root.as_uri()
    else:
        uri = root.resolve().as_uri()
    return uri if uri.endswith("/") else f"{uri}/"


def _to_relative_posix(target: Path | str, root: Path | PureWindowsPath) -> str:
    """Convert target path to a repo-relative POSIX path string with forward slashes."""
    if not target:
        return "."

    if isinstance(root, PureWindowsPath) or _is_windows_style_path(target):
        t_win = PureWindowsPath(str(target))
        r_win = PureWindowsPath(str(root))
        try:
            return t_win.relative_to(r_win).as_posix()
        except ValueError:
            t_posix = t_win.as_posix()
            r_posix = r_win.as_posix()
            # Strip drive letter if both share the same drive
            if t_win.drive.lower() == r_win.drive.lower() and t_win.drive:
                t_posix = t_posix[len(t_win.drive):]
                r_posix = r_posix[len(r_win.drive):]
                return posixpath.relpath(t_posix, r_posix)
            return t_win.name or "."

    t_path = Path(target)
    r_path = Path(root).resolve()
    if not t_path.is_absolute():
        t_path = (r_path / t_path).resolve()
    else:
        t_path = t_path.resolve()

    try:
        return t_path.relative_to(r_path).as_posix()
    except ValueError:
        try:
            return os.path.relpath(str(t_path), str(r_path)).replace("\\", "/")
        except ValueError:
            return t_path.name or "."


def _format_location(target: Path | str, root: Path | PureWindowsPath) -> list[dict[str, Any]]:
    """Format artifact location for SARIF result as a %SRCROOT%-relative POSIX path."""
    uri = _to_relative_posix(target, root)
    return [
        {
            "physicalLocation": {
                "artifactLocation": {
                    "uri": uri,
                    "uriBaseId": "%SRCROOT%",
                },
                "region": {
                    "startLine": 1,
                },
            }
        }
    ]


def _pick_manifest_file(manifest: ProjectManifest, prefer_lockfile: bool = False) -> Path | str:
    """Select the primary manifest or lockfile path from a ProjectManifest."""
    if prefer_lockfile:
        if manifest.lockfile_path:
            return manifest.lockfile_path
        if manifest.manifest_files:
            return manifest.manifest_files[0]
    else:
        if manifest.manifest_files:
            return manifest.manifest_files[0]
        if manifest.lockfile_path:
            return manifest.lockfile_path
    return manifest.project_path


def format_sarif(
    report: ResolutionReport,
    security_report: SecurityReport | None = None,
    manifests: list[ProjectManifest] | None = None,
    sarif_root: Path | str | None = None,
) -> str:
    """
    Generate valid SARIF 2.1.0 JSON string from resolution and security reports.
    """
    root_path = _resolve_sarif_root(sarif_root, manifests, report, security_report)

    manifest_by_key: dict[str, ProjectManifest] = {}
    default_manifest: ProjectManifest | None = manifests[0] if manifests else None
    if manifests:
        for m in manifests:
            manifest_by_key[str(m.project_path)] = m
            if not _is_windows_style_path(m.project_path):
                manifest_by_key[str(m.project_path.resolve())] = m
            if m.project_name:
                manifest_by_key.setdefault(m.project_name, m)

    def _find_target(project_ref: str | Path, prefer_lockfile: bool = False) -> Path | str:
        ref_str = str(project_ref) if project_ref else ""
        matched = manifest_by_key.get(ref_str)
        if matched is None and ref_str and not _is_windows_style_path(ref_str):
            matched = manifest_by_key.get(str(Path(ref_str).resolve()))
        if matched is None:
            matched = default_manifest
        if matched is not None:
            return _pick_manifest_file(matched, prefer_lockfile=prefer_lockfile)
        return project_ref or "."

    raw_results: list[dict[str, Any]] = []
    used_rule_ids: set[str] = set()

    # 1. Map ResolutionReport issues
    for issue in report.issues:
        if issue.severity == Severity.OK:
            continue

        rule_id = CATEGORY_TO_RULE_ID.get(issue.category, "ZG001")
        used_rule_ids.add(rule_id)
        level = _severity_to_sarif_level(issue.severity)
        target_file = _find_target(issue.source_project, prefer_lockfile=False)

        raw_results.append({
            "ruleId": rule_id,
            "level": level,
            "message": {
                "text": issue.message,
            },
            "locations": _format_location(target_file, root_path),
        })

    # 2. Map SecurityReport advisories
    if security_report:
        for adv in security_report.advisories:
            rule_id, level = _vulnerability_severity_to_sarif(adv.severity)
            used_rule_ids.add(rule_id)

            cve_str = f" ({adv.cve_id})" if adv.cve_id else ""
            msg = f"{adv.package_name}@{adv.installed_version} has {adv.severity.value} vulnerability {adv.id}{cve_str}: {adv.summary}"
            target_file = _find_target(adv.project_path, prefer_lockfile=True)

            raw_results.append({
                "ruleId": rule_id,
                "level": level,
                "message": {
                    "text": msg,
                },
                "locations": _format_location(target_file, root_path),
            })

    # Build active rules catalog
    rules = [
        RULE_DEFINITIONS[rid]
        for rid in sorted(used_rule_ids)
        if rid in RULE_DEFINITIONS
    ]
    if not rules:
        # Include default rule definition if no issues were reported
        rules = list(RULE_DEFINITIONS.values())[:1]

    rule_id_to_index = {rule["id"]: idx for idx, rule in enumerate(rules)}

    results: list[dict[str, Any]] = []
    for res in raw_results:
        res["ruleIndex"] = rule_id_to_index.get(res["ruleId"], 0)
        results.append(res)

    invocations: list[dict[str, Any]] = []
    is_successful = True
    notifications: list[dict[str, Any]] = []

    if security_report and not getattr(security_report, "complete", True):
        is_successful = False
        for err in getattr(security_report, "errors", []):
            notifications.append({
                "message": {"text": err},
                "level": "error",
            })
        if not notifications:
            notifications.append({
                "message": {"text": "Security vulnerability scan was incomplete."},
                "level": "error",
            })

    inv_obj: dict[str, Any] = {
        "executionSuccessful": is_successful,
    }
    if notifications:
        inv_obj["toolExecutionNotifications"] = notifications
    invocations.append(inv_obj)

    sarif_doc = {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "ZeroGravity",
                        "version": __version__,
                        "semanticVersion": __version__,
                        "informationUri": "https://github.com/Rioeio/ZeroGravity",
                        "rules": rules,
                    }
                },
                "originalUriBaseIds": {
                    "%SRCROOT%": {
                        "uri": _root_to_uri(root_path),
                    }
                },
                "invocations": invocations,
                "results": results,
            }
        ],
    }

    return json.dumps(sarif_doc, indent=2)
