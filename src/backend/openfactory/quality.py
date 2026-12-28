"""The factory-owned quality gate: complexity and duplication (ADR 0039).

The analyzers run in the `openfactory-quality` image over a throwaway copy of
the workspace, without network access. Nothing of the project configures them:
not its tools, its setup command, its checks, or its analyzer files.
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

from .checks import GATE_STAGE_DIR
from .config import Settings
from .quality_scan import Finding, scan
from .sandbox import DockerSandbox, SandboxError
from .views import all_files

__all__ = ["Finding", "QualityGate", "QualityOutcome", "scan"]

# Keeps a prompt usable and leaves room within a delegate's brief (20,000
# characters) for what surrounds it; the full report has no limit.
REPORT_LIMIT = 16_000
_LISTED_FILES = 100
_CODE_LIMIT = 2000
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
        listed = counts if limit is None else counts[:_LISTED_FILES]
        head = [f"Quality gate: {len(findings)} finding(s) in {len(counts)} file(s)."]
        head += [f"- {file}: {count}" for file, count in listed]
        if len(listed) < len(counts):
            head.append(f"- and {len(counts) - len(listed)} more file(s)")
        body: list[str] = []
        size = sum(len(line) + 1 for line in head)
        current = None
        shown = 0
        for finding, entry in zip(findings, entries, strict=True):
            block = entry if finding.file == current else f"\n== {finding.file} ==\n{entry}"
            # The first finding is always listed, so the report stays actionable.
            if limit is not None and shown and size + len(block) > limit:
                break
            body.append(block)
            size += len(block) + 1
            current = finding.file
            shown += 1
        if shown < len(findings):
            body.append(f"\n{len(findings) - shown} finding(s) omitted from this report.")
        return "\n".join([*head, *body])


def _entry(finding: Finding, *, bounded: bool) -> str:
    code = finding.code
    if bounded and len(code) > _CODE_LIMIT:
        code = code[:_CODE_LIMIT] + "…"
    return (
        f"{finding.file}:{finding.line} [{finding.analyzer}/{finding.rule}] "
        f"measured {finding.measured}, limit {finding.required}\n"
        f"Fix: {finding.fix}\n```\n{code}\n```"
    )


def _parse(output: str) -> list[Finding]:
    """The scanner's answer; anything but a complete one is a `ValueError`."""
    data = json.loads(output)
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("the output carries no list of findings")
    expected = {field.name: field.type for field in fields(Finding)}
    findings = []
    for item in data["findings"]:
        if not isinstance(item, dict) or set(item) != set(expected):
            raise ValueError("a finding lacks fields or carries unknown ones")
        for name, kind in expected.items():
            if type(item[name]).__name__ != kind:
                raise ValueError(f"the finding field {name!r} is not of type {kind}")
        findings.append(Finding(**item))
    return findings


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
            outcome = await self._scan(workspace, round_dir, run_id)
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

    async def _scan(self, workspace: Path, round_dir: Path, run_id: str) -> QualityOutcome:
        copy = round_dir / "workspace"
        copy.mkdir(parents=True)
        await self._stage(workspace.resolve(), copy)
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
            return QualityOutcome(findings=_parse(result.stdout))
        except ValueError as exc:
            error = f"the analyzers gave unreadable output: {exc}"
            return QualityOutcome(findings=[], unavailable=True, error=error)

    async def _stage(self, workspace: Path, copy: Path) -> None:
        """Copy every tracked or non-ignored file of the workspace."""
        for rel in await self._files(workspace, copy.parent):
            source = workspace / rel
            # A link may lead anywhere; its target is scanned where it lives.
            if source.is_symlink() or not source.is_file():
                continue
            if not source.resolve().is_relative_to(workspace):
                continue
            (copy / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, copy / rel)

    async def _files(self, workspace: Path, home: Path) -> list[str]:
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
