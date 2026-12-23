"""OpenFactory — a cockpit-driven factory for agentic software development."""

import os

# LangGraph's checkpoint serde must only revive types this package
# deliberately serializes. Strict mode makes that an error instead of a
# warning, so an unregistered type can never slip into the checkpoints
# unnoticed. Set before any langgraph serde module is imported.
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")

# Release images bake the unified product version in as OPENFACTORY_VERSION;
# source checkouts fall back to the package version. Both surface through
# /api/health, /api/config, and the cockpit.
_PACKAGE_VERSION = "0.1.0"
__version__ = os.environ.get("OPENFACTORY_VERSION") or _PACKAGE_VERSION
