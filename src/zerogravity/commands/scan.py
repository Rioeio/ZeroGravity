"""
`zg scan` command — Full project scan.

Parses manifests in the target directory, probes the OS state,
runs conflict detection, and renders a comprehensive report.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Optional

import typer

from zerogravity.config import ConfigError, load_config
from zerogravity.ui.console import console, print_banner, print_error, print_info, print_section

EXCLUDED_DIR_NAMES = {
    "node_modules", "dist", "build", "target", "out",
    "__pycache__", "site-packages", ".git", ".hg", ".svn",
    ".venv", "venv", "env", ".env", ".tox", ".mypy_cache",
    ".pytest_cache", ".next", ".cache", ".nuxt",
}


def _iter_scan_dirs(root: Path, extra_excludes: list[str] | None = None):
    """
    Yield root and every subdirectory worth checking for a manifest,
    pruning vendor/build/VCS directories and user-configured exclusions
    instead of descending into them.
    """
    custom_excludes = set(extra_excludes or [])
    yield root
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            children = [c for c in current.iterdir() if c.is_dir()]
        except (PermissionError, OSError):
            continue
        for child in children:
            if child.name in EXCLUDED_DIR_NAMES or child.name.startswith("."):
                continue
            if child.name in custom_excludes:
                continue
            rel_str = child.relative_to(root).as_posix()
            if any(fnmatch.fnmatch(rel_str, pat) or fnmatch.fnmatch(child.name, pat) for pat in custom_excludes):
                continue
            yield child
            stack.append(child)


def scan_command(
    paths: Optional[list[str]] = typer.Argument(
        None,
        help="Project directories to scan. Defaults to current directory.",
    ),
    output_format: str = typer.Option(
        "table",
        "--format",
        "-f",
        help="Output format: table (default), json, sarif, or junit.",
    ),
    verbose: int = typer.Option(
        0,
        "--verbose",
        "-v",
        count=True,
        help="Increase verbosity (-v for INFO, -vv for DEBUG).",
    ),
    quiet: bool = typer.Option(
        False,
        "--quiet",
        "-q",
        help="Quiet mode: suppress non-essential output (ERROR only).",
    ),
    no_color: bool = typer.Option(
        False,
        "--no-color",
        help="Disable coloured output.",
    ),
    heal: bool = typer.Option(
        False,
        "--heal",
        help="Run self-healing after scan.",
    ),
    no_history: bool = typer.Option(
        False,
        "--no-history",
        help="Bypass historical cross-project checks.",
    ),
    recursive: bool = typer.Option(
        False,
        "--recursive",
        "-r",
        help="Search for all subdirectories containing manifest files.",
    ),
    no_cache: bool = typer.Option(
        False,
        "--no-cache",
        help="Bypass scan-result cache and force full re-parsing.",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Run in offline mode without querying online package registries.",
    ),
    check_host_anyway: bool = typer.Option(
        False,
        "--check-host-anyway",
        help="Check host system binaries even for containerized/devcontainer projects.",
    ),
    fail_on: str = typer.Option(
        "none",
        "--fail-on",
        help="Fail with exit code 1 if vulnerabilities at or above threshold: none, low, medium, high, critical.",
    ),
    fail_on_outdated: str = typer.Option(
        "none",
        "--fail-on-outdated",
        help="Fail with exit code 1 if outdated dependencies at or above threshold: none, patch, minor, major.",
    ),
    include_transitive: bool = typer.Option(
        False,
        "--include-transitive",
        help="Include transitive dependencies in outdated check (defaults to direct dependencies only).",
    ),
    sarif_root: Optional[str] = typer.Option(
        None,
        "--sarif-root",
        help="Root directory for relative SARIF artifact URIs (defaults to git top-level or scan root).",
    ),
) -> None:
    """
    Scan project directories for dependency conflicts, missing binaries,
    and environment mismatches.
    """
    from zerogravity.formatters.junit import format_junit
    from zerogravity.formatters.sarif import format_sarif
    from zerogravity.outdated.checker import check_outdated_dependencies
    from zerogravity.parsers.registry import detect_and_parse
    from zerogravity.resolver.conflict_detector import detect_conflicts
    from zerogravity.resolver.models import SystemSnapshot
    from zerogravity.scanner.binary_scanner import compute_scoped_binaries, run_scan_sync
    from zerogravity.scanner.env_scanner import get_platform_info
    from zerogravity.scanner.version_manager import detect_all_managers_sync
    from zerogravity.security.scanner import scan_vulnerabilities
    from zerogravity.ui.console import configure_environment
    from zerogravity.ui.renderers import (
        render_conflict_report,
        render_outdated_summary,
        render_project_manifest,
        render_security_summary,
        render_system_snapshot,
    )

    configure_environment(verbose=verbose, quiet=quiet, no_color=no_color)

    project_paths = [Path(p).resolve() for p in paths] if paths else [Path.cwd()]

    for project_path in project_paths:
        if not project_path.is_dir():
            print_error(f"Not a directory: {project_path}")
            raise typer.Exit(code=1)

    if output_format == "table" and not quiet:
        print_banner()

    # Load configuration
    try:
        config = load_config(project_paths[0] if project_paths else None)
    except ConfigError as err:
        print_error(str(err))
        raise typer.Exit(code=2)

    # ── Step 1: Parse project manifests ──────────────────────────────────
    manifests = []
    with console.status("[zg.accent]Parsing project manifests...[/]", spinner="dots"):
        for project_path in project_paths:
            try:
                proj_config = load_config(project_path) if len(project_paths) > 1 else config
            except ConfigError as err:
                print_error(str(err))
                raise typer.Exit(code=2)
            if recursive:
                for sub_path in _iter_scan_dirs(project_path, extra_excludes=proj_config.exclude):
                    sub_manifests = detect_and_parse(sub_path, use_cache=not no_cache)
                    if sub_manifests:
                        manifests.extend(sub_manifests)
            else:
                project_manifests = detect_and_parse(project_path, use_cache=not no_cache)
                if project_manifests:
                    manifests.extend(project_manifests)

        # Remove duplicates
        seen = set()
        unique_manifests = []
        for m in manifests:
            if m.project_path not in seen:
                seen.add(m.project_path)
                unique_manifests.append(m)
        manifests = unique_manifests

    if not manifests:
        if output_format == "table":
            paths_str = ", ".join(str(p) for p in project_paths)
            print_info(f"No supported manifest files found in {paths_str}")
            print_info("Supported: package.json, requirements.txt, pyproject.toml")
    elif output_format == "table":
        print_section("Project Manifests")
        for manifest in manifests:
            render_project_manifest(manifest)

    # ── Step 2: Probe OS state ───────────────────────────────────────────
    with console.status("[zg.accent]Scanning system binaries...[/]", spinner="dots"):
        scoped_binaries = compute_scoped_binaries(
            manifests,
            custom_map=config.binary_map if config else None,
        )
        binaries = run_scan_sync(binaries=scoped_binaries)
        platform_info = get_platform_info()
        version_managers = detect_all_managers_sync()

    snapshot = SystemSnapshot(
        binaries=binaries,
        platform=platform_info,
        version_managers=version_managers,
    )

    if verbose and output_format == "table":
        render_system_snapshot(snapshot)

    # ── Step 3: Run conflict detection ───────────────────────────────────
    with console.status("[zg.accent]Analyzing conflicts...[/]", spinner="dots"):
        report = detect_conflicts(
            manifests,
            snapshot,
            include_history=not no_history,
            config=config,
            check_host_anyway=check_host_anyway,
        )

    if output_format == "table":
        render_conflict_report(report)

    # ── Step 4: Check outdated dependencies ──────────────────────────────
    outdated_report = None
    effective_offline = offline or not (config.network_enabled if config else True)
    if manifests:
        with console.status("[zg.accent]Checking package registries for updates...[/]", spinner="dots"):
            outdated_report = check_outdated_dependencies(
                manifests,
                offline=effective_offline,
                include_transitive=include_transitive,
                max_workers=config.network_max_workers if config else 8,
            )
        if output_format == "table":
            render_outdated_summary(outdated_report)

    # ── Step 5: Check security vulnerabilities ───────────────────────────
    security_report = None
    if manifests:
        with console.status("[zg.accent]Querying OSV.dev vulnerability database...[/]", spinner="dots"):
            security_report = scan_vulnerabilities(manifests, offline=effective_offline, no_cache=no_cache)
        if output_format == "table":
            render_security_summary(security_report)

    # ── Step 6: Output formatting ────────────────────────────────────────
    if output_format == "json":
        import json
        result = {
            "complete": (
                (not outdated_report or getattr(outdated_report, "complete", True))
                and (not security_report or getattr(security_report, "complete", True))
            ),
            "errors": (
                (getattr(outdated_report, "errors", []) if outdated_report else [])
                + (getattr(security_report, "errors", []) if security_report else [])
            ),
            "manifests": [
                {
                    "project": str(m.project_path),
                    "ecosystem": m.ecosystem.value,
                    "dependencies": len(m.dependencies),
                    "engine_constraints": m.engine_constraints,
                }
                for m in manifests
            ],
            "issues": [
                {
                    "severity": i.severity.value,
                    "category": i.category.value,
                    "message": i.message,
                    "expected": i.expected,
                    "actual": i.actual,
                    "remediation": i.remediation,
                }
                for i in report.issues
            ],
            "summary": report.summary,
            "outdated": {
                "summary": outdated_report.summary,
                "complete": getattr(outdated_report, "complete", True),
                "errors": getattr(outdated_report, "errors", []),
            } if outdated_report else {},
            "vulnerabilities": {
                "summary": security_report.summary,
                "complete": getattr(security_report, "complete", True),
                "errors": getattr(security_report, "errors", []),
            } if security_report else {},
        }
        console.print_json(json.dumps(result))
    elif output_format == "sarif":
        sarif_doc = format_sarif(
            report,
            security_report=security_report,
            manifests=manifests,
            sarif_root=sarif_root,
        )
        console.print_json(sarif_doc)
    elif output_format == "junit":
        junit_doc = format_junit(report, security_report=security_report, manifests=manifests)
        console.print(junit_doc, soft_wrap=True, highlight=False)

    if heal:
        from zerogravity.commands.heal import heal_command
        heal_command(path=str(project_paths[0]) if project_paths else None, auto_approve=False)

    # Evaluate fail-on and fail-on-outdated thresholds
    scan_exit_code = 0
    thresh_sec = fail_on.lower().strip()
    if thresh_sec not in ("none", "low", "medium", "high", "critical"):
        thresh_sec = "none"

    if thresh_sec != "none" and security_report:
        if not getattr(security_report, "complete", True):
            scan_exit_code = max(scan_exit_code, 2)
        else:
            has_sec = False
            if thresh_sec == "low":
                has_sec = bool(
                    security_report.critical_count
                    or security_report.high_count
                    or security_report.medium_count
                    or security_report.low_count
                )
            elif thresh_sec == "medium":
                has_sec = bool(
                    security_report.critical_count
                    or security_report.high_count
                    or security_report.medium_count
                )
            elif thresh_sec == "high":
                has_sec = bool(security_report.critical_count or security_report.high_count)
            elif thresh_sec == "critical":
                has_sec = bool(security_report.critical_count)

            if has_sec:
                scan_exit_code = max(scan_exit_code, 1)

    thresh_out = fail_on_outdated.lower().strip()
    if thresh_out not in ("none", "patch", "minor", "major"):
        thresh_out = "none"

    if thresh_out != "none" and outdated_report:
        if not getattr(outdated_report, "complete", True):
            scan_exit_code = max(scan_exit_code, 2)
        else:
            has_out = False
            if thresh_out == "patch":
                has_out = bool(
                    outdated_report.major_count
                    or outdated_report.minor_count
                    or outdated_report.patch_count
                )
            elif thresh_out == "minor":
                has_out = bool(outdated_report.major_count or outdated_report.minor_count)
            elif thresh_out == "major":
                has_out = bool(outdated_report.major_count)

            if has_out:
                scan_exit_code = max(scan_exit_code, 1)

    if scan_exit_code != 0:
        raise typer.Exit(code=scan_exit_code)
