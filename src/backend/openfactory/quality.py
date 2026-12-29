"""The factory-owned quality gate: complexity and duplication (ADR 0039).

The analyzers run in the `openfactory-quality` image over throwaway copies of
the workspace, without network access. Nothing of the project configures them:
not its tools, its setup command, its checks, or its analyzer files.

Tests and source are scanned apart, each as the view of the role that writes
them: the two are developed independently, so what they repeat of each other is
no duplicate.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import uuid
from collections import Counter
from dataclasses import dataclass, fields
from pathlib import Path

from .agents.base import AgentRole
from .checks import GATE_STAGE_DIR
from .config import Settings
from .layout import parse_layout
from .quality_scan import Finding, scan
from .sandbox import DockerSandbox, SandboxError
from .views import all_files, role_view

__all__ = ["Finding", "QualityGate", "QualityOutcome", "scan"]

# Keeps a prompt usable and leaves room within a delegate's brief (20,000
# characters) for what surrounds it; the full report has no limit.
REPORT_LIMIT = 16_000
_LISTED_FILES = 100
_CODE_LIMIT = 2000
# The roles whose views divide the project's files between them.
_SCANNED_ROLES = (AgentRole.TESTER, AgentRole.IMPLEMENTER)
_COMMAND = ["python3", "-I", "/opt/quality/quality_scan.py", "/workspace"]


@dataclass
class QualityOutcome:
    findings: list[Finding]
    # The analyzers did not give a readable answer, so nothing is known.
    unavailable: bool = False
    error: str = ""

    @property
    def passed(self) -> bool:
        return not self.findings and not self.unavailable

    @property
    def report(self) -> str:
        """The report bounded to what a prompt can carry ('' when passed)."""
        return self._render(REPORT_LIMIT)

    @property
    def full_report(self) -> str:
        return self._render(None)

    def _render(self, limit: int | None) -> str:
        if self.passed:
            return ""
        if self.unavailable:
            error = self.error if limit is None else self.error[-limit // 2 :]
            return f"The quality gate could not run:\n{error or '(no output)'}"
        findings = sorted(self.findings, key=lambda item: (item.file, item.line, item.rule))
        entries = [_entry(finding, bounded=limit is not None) for finding in findings]
        counts = sorted(Counter(finding.file for finding in findings).items())
        head = _head(counts, len(findings), limit)
        size = sum(len(line) + 1 for line in head)
        room = None if limit is None else limit - size
        body = _body(list(zip(findings, entries, strict=True)), room)
        return "\n".join([*head, *body])


def _head(counts: list[tuple[str, int]], total: int, limit: int | None) -> list[str]:
    """The totals and the findings per file."""
    listed = counts if limit is None else counts[:_LISTED_FILES]
    head = [
        f"Quality gate: {total} finding(s) in {len(counts)} file(s). "
        "Every path is the full path from the workspace root."
    ]
    head += [f"- {file}: {count}" for file, count in listed]
    if len(listed) < len(counts):
        head.append(f"- and {len(counts) - len(listed)} more file(s)")
    return head


def _body(entries: list[tuple[Finding, str]], room: int | None) -> list[str]:
    """The findings grouped by file, as many as `room` characters hold."""
    body: list[str] = []
    size = 0
    current = None
    for finding, entry in entries:
        block = entry if finding.file == current else f"\n== {finding.file} ==\n{entry}"
        # The first finding is always listed, so the report stays actionable.
        if room is not None and body and size + len(block) > room:
            break
        size += len(block) + 1
        current = finding.file
        body.append(block)
    if len(body) < len(entries):
        body.append(f"\n{len(entries) - len(body)} finding(s) omitted from this report.")
    return body


def _entry(finding: Finding, *, bounded: bool) -> str:
    code = finding.code
    if bounded and len(code) > _CODE_LIMIT:
        code = code[:_CODE_LIMIT] + "…"
    return (
        f"{finding.file}:{finding.line} [{finding.analyzer}/{finding.rule}] "
        f"measured {finding.measured}, limit {finding.required}\n"
        f"Fix: {finding.fix}\n```\n{code}\n```"
    )


def _parse(output: str, scanned: set[str]) -> list[Finding]:
    """The scanner's answer; anything but a complete one is a `ValueError`.

    `scanned` holds the workspace-relative paths of the files it was given. A
    finding names one of them in full, or nobody could tell which file it means.
    """
    data = json.loads(output)
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("the output carries no list of findings")
    expected = {field.name: field.type for field in fields(Finding)}
    return [_finding(item, expected, scanned) for item in data["findings"]]


def _finding(item: object, expected: dict, scanned: set[str]) -> Finding:
    if not isinstance(item, dict) or set(item) | {"fingerprint"} != set(expected):
        raise ValueError("a finding lacks fields or carries unknown ones")
    for name, kind in ((name, expected[name]) for name in item):
        if type(item[name]).__name__ != kind:
            raise ValueError(f"the finding field {name!r} is not of type {kind}")
    if item["file"] not in scanned:
        raise ValueError(f"a finding names {item['file']!r}, which is no scanned path")
    return Finding(**item)


class QualityGate:
    def __init__(self, settings: Settings, *, sandbox: DockerSandbox | None = None) -> None:
        self.settings = settings
        self.sandbox = sandbox or DockerSandbox(settings)

    async def run(self, workspace: Path, *, run_id: str, emit) -> QualityOutcome:
        await _progress(emit, "Running quality analyzers", "running")
        safe = re.sub(r"[^a-zA-Z0-9_.-]", "-", run_id)[:60]
        round_dir = (
            self.settings.workspaces_dir / GATE_STAGE_DIR / safe / f"quality-{uuid.uuid4().hex[:8]}"
        )
        try:
            outcome = await self._scan_views(workspace.resolve(), round_dir, run_id)
        except (SandboxError, OSError) as exc:
            outcome = QualityOutcome(findings=[], unavailable=True, error=str(exc))
        finally:
            shutil.rmtree(round_dir, ignore_errors=True)
            try:
                round_dir.parent.rmdir()
            except OSError:
                pass
        state = "passed" if outcome.passed else "failed"
        await _progress(emit, f"Quality analyzers {state}", state)
        return outcome

    async def _scan_views(self, workspace: Path, round_dir: Path, run_id: str) -> QualityOutcome:
        """One outcome over both views; a view that cannot be judged decides it."""
        round_dir.mkdir(parents=True)
        files = await self._files(workspace, round_dir)
        layout = parse_layout(workspace)
        findings: list[Finding] = []
        for role in _SCANNED_ROLES:
            view = role_view(role, layout)
            copy = round_dir / role
            copy.mkdir()
            owned = [rel for rel in files if view.owns(rel) is not None]
            _stage(workspace, copy, owned)
            outcome = await self._scan(copy, set(owned), run_id)
            if outcome.unavailable:
                return outcome
            findings += outcome.findings
        return QualityOutcome(findings)

    async def _scan(self, copy: Path, scanned: set[str], run_id: str) -> QualityOutcome:
        result = await self.sandbox.run(
            copy,
            list(_COMMAND),
            run_id=run_id,
            role="quality",
            image=self.settings.quality_image,
            labels={"openfactory.role": "gate"},
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[-4000:]
            error = f"the analyzers exited with code {result.returncode}: {detail}"
            return QualityOutcome(findings=[], unavailable=True, error=error)
        try:
            return QualityOutcome(findings=_parse(result.stdout, scanned))
        except ValueError as exc:
            error = f"the analyzers gave unreadable output: {exc}"
            return QualityOutcome(findings=[], unavailable=True, error=error)

    async def _files(self, workspace: Path, home: Path) -> list[str]:
        """Every tracked or non-ignored file of the workspace."""
        git_dir = self.settings.git_dirs_dir / f"{workspace.name}.git"
        if not git_dir.is_dir():
            git_dir = workspace / ".git"
        if not git_dir.is_dir():
            # No repository, so nothing is ignored.
            return [rel for rel in all_files(workspace) if not rel.startswith(".openfactory/")]
        process = await asyncio.create_subprocess_exec(
            "git",
            "--git-dir",
            str(git_dir),
            "--work-tree",
            str(workspace),
            "-c",
            f"safe.directory={workspace}",
            "-c",
            "core.fsmonitor=false",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            cwd=workspace,
            env={"PATH": os.environ.get("PATH", ""), "HOME": str(home)},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            detail = stderr.decode(errors="replace").strip()[-2000:]
            raise SandboxError(f"could not list the files to scan: {detail}")
        names = {os.fsdecode(name) for name in stdout.split(b"\0") if name}
        return sorted(name for name in names if not name.startswith(".openfactory/"))


def _stage(workspace: Path, copy: Path, files: list[str]) -> None:
    for rel in files:
        source = workspace / rel
        # A link may lead anywhere; its target is scanned where it lives.
        if source.is_symlink() or not source.is_file():
            continue
        if not source.resolve().is_relative_to(workspace):
            continue
        (copy / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copy / rel)


async def _progress(emit, message: str, state: str) -> None:
    data = {"stream": "checks", "kind": "progress", "check": "quality", "state": state}
    await emit("log", message, data)


def get_quality_gate(settings: Settings) -> QualityGate:
    # The deterministic gate belongs to the test factory; production always
    # runs the containerized analyzers.
    if settings.testing:
        from .testing import FakeQualityGate

        return FakeQualityGate(settings)

    return QualityGate(settings)
