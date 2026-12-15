"""OpenFactory — a cockpit-driven factory for agentic software development."""

import os

# Release images bake the unified product version in as OPENFACTORY_VERSION;
# source checkouts fall back to the package version. Both surface through
# /api/health, /api/config, and the cockpit.
_PACKAGE_VERSION = "0.1.0"
__version__ = os.environ.get("OPENFACTORY_VERSION") or _PACKAGE_VERSION
