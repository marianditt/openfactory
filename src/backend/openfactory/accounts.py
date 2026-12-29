"""The AI accounts agents run on.

The user signs in with the harness's own login, in a terminal that runs that
login and nothing else. The credential stays in a storage volume only this
account's containers mount: the backend neither reads, copies, nor logs it.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from dataclasses import dataclass, field

from .agents.base import AgentRole
from .config import Settings
from .egress import PORT
from .harnesses import HARNESSES
from .harnesses.base import ACCOUNT, FACTORY, Access, Harness, Limit, Model
from .models import ModelChoice, Quality
from .presets import preset
from .sandbox import DockerSandbox, SandboxError
from .store import Store

logger = logging.getLogger(__name__)

KEY_QUALITY = "quality"
DEFAULT_QUALITY: Quality = "balanced"
_READ_ONLY = Access(writes=False, hidden=(), memory=".openfactory/memory.md")


class AccountError(RuntimeError):
    """An account operation failed; the message is meant for the user."""


@dataclass
class Reading:
    """What one harness run said, gathered from its events."""

    texts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    limit: Limit | None = None
    signed_out: bool = False


def storage(settings: Settings, harness: Harness) -> str:
    return f"{settings.account_volume}-{harness.name}"


def get_harness(name: str) -> Harness:
    try:
        return HARNESSES[name]
    except KeyError:
        raise AccountError(f"There is no AI account called {name!r}.") from None


class Accounts:
    def __init__(
        self, settings: Settings, store: Store, *, sandbox: DockerSandbox | None = None
    ) -> None:
        self.settings = settings
        self.store = store
        self.sandbox = sandbox or DockerSandbox(settings)
        self._building = asyncio.Lock()
        self._proxy: str | None = None

    # ── containers ──────────────────────────────────────────────────────────

    async def environment(self, harness: Harness) -> dict[str, str]:
        """A harness container's environment: its own, plus the only way out."""
        if self._proxy is None:
            self._proxy = self.settings.agent_proxy_url or await self._host_proxy()
        return {**harness.environment, "HTTPS_PROXY": self._proxy, "HTTP_PROXY": self._proxy}

    async def _host_proxy(self) -> str:
        """The proxy of a backend outside Docker, as the agent network sees it."""
        network = self.settings.agent_network
        process = await asyncio.create_subprocess_exec(
            shutil.which("docker") or "docker",
            "network", "inspect", network, "--format", "{{(index .IPAM.Config 0).Gateway}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        address = (await process.communicate())[0].decode().strip()
        if not address:
            raise SandboxError(f"The Docker network {network} is missing. Run `openfactory up`.")
        return f"http://{address}:{PORT}"

    async def ensure_image(self, harness: Harness) -> str:
        """Build the harness's image if this machine has to build its own."""
        image = harness.image(self.settings)
        if harness.dockerfile is None:
            return image
        async with self._building:
            if await self._docker("image", "inspect", image) != 0:
                await self.sandbox.build_image(
                    image,
                    ["--build-arg", f"BASE={self.settings.agent_image}", "-"],
                    dockerfile=harness.dockerfile,
                )
        return image

    async def _docker(self, *arguments: str) -> int:
        process = await asyncio.create_subprocess_exec(
            shutil.which("docker") or "docker",
            *arguments,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return await process.wait()

    async def run(self, harness: Harness, command: list[str], *, volumes=(), on_line=None):
        return await self.sandbox.run(
            None,
            command,
            run_id="account",
            image=await self.ensure_image(harness),
            on_line=on_line,
            volumes=[(storage(self.settings, harness), ACCOUNT), *volumes],
            extra_env=await self.environment(harness),
        )

    # ── signing in and out ──────────────────────────────────────────────────

    async def login_command(self, name: str, method: str) -> tuple[str, list[str]]:
        """The container name and command line of an interactive sign-in."""
        harness = get_harness(name)
        command = harness.login_methods.get(method)
        if command is None:
            raise AccountError("There is no such way to sign in.")
        image = await self.ensure_image(harness)
        # Created here so `openfactory reset` finds and deletes it by label.
        await self._docker(
            "volume", "create", "--label", "openfactory.managed=true",
            storage(self.settings, harness),
        )  # fmt: skip
        container = f"openfactory-login-{name}-{uuid.uuid4().hex[:8]}"
        return container, self.sandbox.build_command(
            None,
            command,
            name=container,
            image=image,
            labels={"openfactory.run": "account"},
            volumes=[(storage(self.settings, harness), ACCOUNT)],
            extra_env=await self.environment(harness),
            interactive=True,
        )

    async def signed_in(self, harness: Harness) -> bool:
        """Ask the program itself whether it holds a login."""
        result = await self.run(harness, harness.status_command)
        return harness.signed_in(result.returncode, result.stdout)

    async def finish_login(self, name: str) -> bool:
        """Record the outcome of a sign-in, and give agents models to use."""
        if not await self.signed_in(get_harness(name)):
            return False
        await self.store.set_login(name, uuid.uuid4().hex)
        await self._reapply_quality()
        return True

    async def disconnect(self, name: str) -> None:
        """Sign out and delete everything the account stored."""
        harness = get_harness(name)
        await self.store.set_login(name, None)
        try:
            await self.run(harness, harness.logout_command)
        except SandboxError as exc:
            # The login is deleted below either way; only the provider's own
            # list of sessions may still show it.
            logger.warning("could not sign out of %s cleanly: %s", name, exc)
        volume = storage(self.settings, harness)
        if (
            await self._docker("volume", "rm", "--force", volume) != 0
            and await self._docker("volume", "inspect", volume) == 0
        ):
            raise AccountError(
                f"{harness.label} is disconnected, but its stored login could not be deleted "
                "because a run is still using it. Cancel the run, then disconnect again."
            )
        await self._reapply_quality()

    # ── models ──────────────────────────────────────────────────────────────

    async def models(self, name: str) -> list[Model]:
        harness = get_harness(name)
        command = harness.models_command()
        if command is None:
            return harness.models("")
        result = await self.run(harness, command)
        if result.returncode != 0:
            raise AccountError(f"{harness.label} did not list its models. Try again in a moment.")
        return harness.models(result.stdout)

    async def check(self, choice: ModelChoice) -> str | None:
        """Ask a model for one word; return why it cannot be used, if so.

        A model that is out of allowance exists and will work again, so it
        passes: that is what the next entry in the list is for.
        """
        harness = get_harness(choice.account)
        if choice.account not in await self.store.get_logins():
            return f"Connect {harness.label} before choosing its models."
        reading = Reading()

        async def on_line(line: str) -> None:
            gather(reading, harness.read(line))

        config = self.settings.agents_dir / f"check-{uuid.uuid4().hex}"
        try:
            write_config(config, harness, _READ_ONLY)
            result = await self.run(
                harness,
                harness.command(
                    model=choice.model, session=str(uuid.uuid4()), resume=False, prompt="Say OK."
                ),
                volumes=[(f"{self.settings.host_path_for(config)}", f"{FACTORY}:ro")],
                on_line=on_line,
            )
        finally:
            shutil.rmtree(config, ignore_errors=True)
        if reading.limit is not None or (result.returncode == 0 and reading.texts):
            return None
        detail = reading.errors[-1] if reading.errors else result.stderr.strip()[-300:]
        return f"{harness.label} could not run {choice.model}: {detail or 'it gave no answer'}"

    async def quality(self) -> Quality | None:
        """The chosen quality level, or None for the user's own lists."""
        return (await self.store.get_factory_settings()).get(KEY_QUALITY) or None

    async def set_quality(self, level: Quality) -> None:
        """Give every agent the models of one quality level.

        Each model is tried first, so a level never contains one the account
        does not include.
        """
        wanted = preset(level)
        usable = await self._answering(wanted)
        lists = {
            role: [choice for choice in choices if choice in usable]
            for role, choices in wanted.items()
        }
        if not all(lists.values()):
            raise AccountError(
                "None of the models for this quality level answered. Choose models yourself "
                "under Customize, or connect another AI account."
            )
        await self.store.set_agent_models(lists)
        await self.store.set_factory_settings({KEY_QUALITY: level})

    async def _answering(self, wanted: dict) -> set[ModelChoice]:
        """The models of connected accounts that answer when tried."""
        logins = await self.store.get_logins()
        candidates = {
            choice for choices in wanted.values() for choice in choices if choice.account in logins
        }
        results = await asyncio.gather(*(self.check(choice) for choice in candidates))
        return {
            choice for choice, problem in zip(candidates, results, strict=True) if problem is None
        }

    async def set_models(self, agent: AgentRole, choices: list[ModelChoice]) -> None:
        """Save the user's own list for one agent, after trying new entries."""
        known = await self.store.get_agent_models(agent)
        for choice in choices:
            if choice not in known and (problem := await self.check(choice)):
                raise AccountError(problem)
        await self.store.set_agent_models({agent: choices})
        await self.store.set_factory_settings({KEY_QUALITY: ""})

    async def _reapply_quality(self) -> None:
        """Follow a changed set of accounts, unless the user chose the models."""
        chosen = [await self.store.get_agent_models(role) for role in AgentRole]
        level = await self.quality()
        if level is None and any(chosen):
            return
        if not await self.store.get_logins():
            return
        try:
            await self.set_quality(level or DEFAULT_QUALITY)
        except AccountError as exc:
            logger.warning("could not choose models: %s", exc)


def write_config(directory, harness: Harness, access: Access, extra: dict | None = None) -> None:
    """Write one round's read-only configuration directory."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in {**harness.files(access), **(extra or {})}.items():
        (directory / name).write_text(content, encoding="utf-8")


def gather(reading: Reading, event) -> None:
    """Add one event to what the run said so far."""
    if event.text:
        reading.texts.append(event.text)
    if event.error:
        reading.errors.append(event.error)
    if event.limit is not None and (reading.limit is None or event.limit.resets_at):
        reading.limit = event.limit
    reading.signed_out = reading.signed_out or event.signed_out
