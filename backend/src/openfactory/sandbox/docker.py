"""Docker invocation for the per-job sandbox."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings


class SandboxError(RuntimeError):
    pass


@dataclass
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    command: list[str]


def _safe_name(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "-", value)[:60]


class DockerSandbox:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _binary(self) -> str:
        docker = shutil.which("docker")
        if docker is None:
            raise SandboxError(
                "docker was not found. The real agent path needs Docker; "
                "set OPENFACTORY_FAKE_AGENT=1 to use the deterministic agent."
            )
        return docker

    def build_command(self, host_workspace: Path, command: list[str], *, name: str) -> list[str]:
        uid = self.settings.sandbox_uid
        gid = self.settings.sandbox_gid
        return [
            self._binary(),
            "run",
            "--rm",
            "--init",
            "--name",
            name,
            "--network",
            self.settings.sandbox_network,
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=256m,mode=1777",
            "--tmpfs",
            "/home/agent:rw,noexec,nosuid,size=256m,mode=1777",
            "--volume",
            f"{host_workspace}:/workspace",
            "--workdir",
            "/workspace",
            "--user",
            f"{uid}:{gid}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "256",
            "--memory",
            "2g",
            "--cpus",
            "2",
            "--env",
            "HOME=/home/agent",
            "--env",
            f"OPENFACTORY_LLM_KEY={self.settings.litellm_master_key}",
            self.settings.sandbox_image,
            *command,
        ]

    def _chown_tree(self, workspace: Path) -> None:
        """When the backend runs as root, hand the workspace to the sandbox user."""
        uid, gid = self.settings.sandbox_uid, self.settings.sandbox_gid
        try:
            os.chown(workspace, uid, gid)
            os.chmod(workspace, 0o775)
        except OSError:
            return
        for path in workspace.rglob("*"):
            try:
                os.chown(path, uid, gid, follow_symlinks=False)
            except OSError:
                continue

    async def run(
        self,
        workspace: Path,
        command: list[str],
        *,
        run_id: str,
        on_line=None,
    ) -> SandboxResult:
        if os.geteuid() == 0:
            self._chown_tree(workspace)
        host_workspace = self.settings.host_workspace_for(workspace)
        name = _safe_name(f"openfactory-job-{run_id}")
        argv = self.build_command(host_workspace, command, name=name)

        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []

        async def pump(stream, sink: list[str], forward: bool) -> None:
            assert stream is not None
            while True:
                raw = await stream.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace")
                sink.append(line)
                if forward and on_line is not None:
                    await on_line(line.rstrip("\n"))

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    pump(process.stdout, stdout_parts, True),
                    pump(process.stderr, stderr_parts, False),
                    process.wait(),
                ),
                timeout=self.settings.sandbox_timeout,
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            cleanup = await asyncio.create_subprocess_exec(
                self._binary(), "rm", "-f", name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await cleanup.wait()
            raise SandboxError(
                f"job exceeded the {self.settings.sandbox_timeout}s sandbox timeout"
            ) from None

        return SandboxResult(
            returncode=process.returncode or 0,
            stdout="".join(stdout_parts),
            stderr="".join(stderr_parts),
            command=argv,
        )
