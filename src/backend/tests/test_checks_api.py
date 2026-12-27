"""Finding a repository's checks before any run exists."""

from __future__ import annotations

import pytest

from openfactory.testing import FixtureRepoProvider


class MakefileProvider(FixtureRepoProvider):
    name = "makefile"

    async def root_files(self, repo_ref: str | None, names: tuple[str, ...]) -> dict[str, str]:  # noqa: ARG002
        assert "Makefile" in names
        return {"Makefile": "lint:\n\ttrue\ntest:\n\ttrue\n"}


async def test_finding_checks_keeps_the_users_own(
    api_stack, api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = MakefileProvider(api_stack.settings)
    monkeypatch.setattr(
        "openfactory.api.routes.get_repo_provider", lambda settings, repo: provider  # noqa: ARG005
    )
    mine = {"name": "make-lint", "command": "./lint.sh", "stage": "precommit", "source": "manual"}
    url = "/api/repo-checks?repo=owner/name"
    saved = await api_client.put(url, json={"checks": [mine], "setup_command": "make install"})
    assert saved.status_code == 200

    found = await api_client.post("/api/repo-checks/discover?repo=owner/name")

    assert found.status_code == 200
    assert found.json() == {
        "checks": [
            mine,
            {
                "name": "make-test",
                "command": "make test",
                "stage": "prepush",
                "source": "discovered",
            },
        ],
        "setup_command": "make install",
    }
    assert (await api_client.get(url)).json() == found.json()
