from __future__ import annotations

from pathlib import Path

from zerogravity.parsers.base import (
    Dependency,
    DependencyType,
    Ecosystem,
    ProjectManifest,
)
from zerogravity.resolver.conflict_detector import detect_conflicts
from zerogravity.resolver.models import (
    IssueCategory,
    Severity,
    SystemSnapshot,
)


def test_no_conflicts_healthy_system(mock_system_snapshot: SystemSnapshot):
    """All engine constraints met — no errors or critical issues."""
    manifest = ProjectManifest(
        project_path=Path("/tmp/proj"),
        project_name="proj",
        ecosystem=Ecosystem.NODE,
        dependencies=[],
        engine_constraints={"node": ">=18.0.0"},
        lockfile_present=True,
        lockfile_path=Path("/tmp/proj/package-lock.json"),
        manifest_files=[Path("/tmp/proj/package.json")],
        metadata={}
    )
    report = detect_conflicts([manifest], mock_system_snapshot)
    assert not any(
        i.severity in (Severity.ERROR, Severity.CRITICAL) for i in report.issues
    )


def test_missing_binary_critical(mock_system_snapshot: SystemSnapshot):
    """Project needs ruby but it's not installed — should be CRITICAL."""
    manifest = ProjectManifest(
        project_path=Path("/tmp/proj"),
        project_name="proj",
        ecosystem=Ecosystem.RUBY,
        dependencies=[],
        engine_constraints={"ruby": ">=3.0.0"},
        lockfile_present=True,
        lockfile_path=Path("/tmp/proj/Gemfile.lock"),
        manifest_files=[Path("/tmp/proj/Gemfile")],
        metadata={}
    )
    report = detect_conflicts([manifest], mock_system_snapshot)
    critical_issues = [i for i in report.issues if i.severity == Severity.CRITICAL]
    assert len(critical_issues) > 0
    assert critical_issues[0].category == IssueCategory.MISSING_BINARY


def test_version_mismatch_error(mock_system_snapshot: SystemSnapshot):
    """Project needs node>=22 but system has 20.11.0 — should be ERROR."""
    manifest = ProjectManifest(
        project_path=Path("/tmp/proj"),
        project_name="proj",
        ecosystem=Ecosystem.NODE,
        dependencies=[],
        engine_constraints={"node": ">=22.0.0"},
        lockfile_present=True,
        lockfile_path=Path("/tmp/proj/package-lock.json"),
        manifest_files=[Path("/tmp/proj/package.json")],
        metadata={}
    )
    report = detect_conflicts([manifest], mock_system_snapshot)
    error_issues = [i for i in report.issues if i.severity == Severity.ERROR]
    assert len(error_issues) > 0
    assert error_issues[0].category == IssueCategory.ENGINE_CONSTRAINT_VIOLATION


def test_version_satisfied_ok(mock_system_snapshot: SystemSnapshot):
    """Project needs node>=18, system has 20.11.0 — should be OK."""
    manifest = ProjectManifest(
        project_path=Path("/tmp/proj"),
        project_name="proj",
        ecosystem=Ecosystem.NODE,
        dependencies=[],
        engine_constraints={"node": ">=18.0.0"},
        lockfile_present=True,
        lockfile_path=Path("/tmp/proj/package-lock.json"),
        manifest_files=[Path("/tmp/proj/package.json")],
        metadata={}
    )
    report = detect_conflicts([manifest], mock_system_snapshot)
    error_issues = [
        i for i in report.issues
        if i.severity in (Severity.ERROR, Severity.CRITICAL)
    ]
    assert len(error_issues) == 0


def test_cross_project_conflict(mock_system_snapshot: SystemSnapshot):
    """Two projects with different python version constraints — should warn."""
    manifest1 = ProjectManifest(
        project_path=Path("/tmp/proj1"),
        project_name="proj1",
        ecosystem=Ecosystem.PYTHON,
        dependencies=[],
        engine_constraints={"python": ">=3.10"},
        lockfile_present=True,
    )
    manifest2 = ProjectManifest(
        project_path=Path("/tmp/proj2"),
        project_name="proj2",
        ecosystem=Ecosystem.PYTHON,
        dependencies=[],
        engine_constraints={"python": "<3.9"},
        lockfile_present=True,
    )
    report = detect_conflicts([manifest1, manifest2], mock_system_snapshot)
    conflict_issues = [
        i for i in report.issues
        if i.category == IssueCategory.CROSS_PROJECT_CONFLICT
    ]
    assert len(conflict_issues) > 0


def test_missing_lockfile_info(mock_system_snapshot: SystemSnapshot):
    """Manifest without lockfile — should produce INFO issue."""
    manifest = ProjectManifest(
        project_path=Path("/tmp/proj"),
        project_name="proj",
        ecosystem=Ecosystem.NODE,
        dependencies=[],
        engine_constraints={"node": ">=18.0.0"},
        lockfile_present=False,
        lockfile_path=None,
    )
    report = detect_conflicts([manifest], mock_system_snapshot)
    info_issues = [
        i for i in report.issues
        if i.category == IssueCategory.LOCKFILE_MISSING
    ]
    assert len(info_issues) > 0
    assert info_issues[0].severity == Severity.INFO


def test_missing_system_dep(mock_system_snapshot: SystemSnapshot):
    """Project has cryptography but no openssl installed — should warn."""
    dep = Dependency(
        name="cryptography",
        version_spec=">=41.0.0",
        resolved_version="41.0.0",
        dep_type=DependencyType.PRODUCTION,
        source="requirements.txt",
    )
    manifest = ProjectManifest(
        project_path=Path("/tmp/proj"),
        project_name="proj",
        ecosystem=Ecosystem.PYTHON,
        dependencies=[dep],
        engine_constraints={},
        lockfile_present=True,
    )
    report = detect_conflicts([manifest], mock_system_snapshot)
    warn_issues = [
        i for i in report.issues
        if i.category == IssueCategory.MISSING_SYSTEM_DEP
    ]
    assert len(warn_issues) > 0


def test_unreadable_and_empty_lockfiles_produce_visible_warnings(tmp_path: Path, mock_system_snapshot, caplog, monkeypatch):
    """A present-but-unreadable and a present-but-empty lockfile each produce a visible warning."""
    import builtins
    import logging

    from zerogravity.parsers.node_parser import NodeParser
    from zerogravity.resolver.models import Severity

    # 1. Present-but-empty lockfile
    empty_proj = tmp_path / "empty_lock_proj"
    empty_proj.mkdir()
    (empty_proj / "package.json").write_text('{"name": "empty-lock", "dependencies": {"lodash": "^4.17.21"}}')
    (empty_proj / "package-lock.json").write_text("")

    manifest_empty = NodeParser().parse(empty_proj)
    report_empty = detect_conflicts([manifest_empty], mock_system_snapshot, include_history=False)
    lock_warnings_empty = [
        i for i in report_empty.issues
        if i.category == IssueCategory.LOCKFILE_MISSING and i.severity == Severity.WARNING
    ]
    assert len(lock_warnings_empty) == 1
    assert "package-lock.json" in lock_warnings_empty[0].message

    # 2. Present-but-unreadable lockfile
    unread_proj = tmp_path / "unreadable_lock_proj"
    unread_proj.mkdir()
    (unread_proj / "package.json").write_text('{"name": "unread-lock", "dependencies": {"lodash": "^4.17.21"}}')
    lock_path = unread_proj / "package-lock.json"
    lock_path.write_text('{"name": "unread-lock", "lockfileVersion": 3}')

    real_open = builtins.open

    def fake_open(file, *args, **kwargs):
        if Path(file) == lock_path:
            raise PermissionError(13, "Permission denied", str(lock_path))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    with caplog.at_level(logging.DEBUG):
        manifest_unread = NodeParser().parse(unread_proj)

    assert any(str(lock_path) in rec.getMessage() for rec in caplog.records)
    report_unread = detect_conflicts([manifest_unread], mock_system_snapshot, include_history=False)
    lock_warnings_unread = [
        i for i in report_unread.issues
        if i.category == IssueCategory.LOCKFILE_MISSING and i.severity == Severity.WARNING
    ]
    assert len(lock_warnings_unread) == 1
    assert "package-lock.json" in lock_warnings_unread[0].message
