"""ROS 2 packages, built by colcon.

A package can need the others, so the whole source root is one colcon
workspace. Its packages are CMake or Python projects as well, but only colcon
can build them.
"""

from __future__ import annotations

from .base import Commands, Language, Project

_ENVIRONMENT = ". /opt/ros/*/setup.sh"
_BUILD = f"{_ENVIRONMENT} && colcon build --base-paths src"


def _commands(project: Project) -> Commands:  # noqa: ARG001 - every language has the same shape
    test = (
        "colcon test --base-paths src --return-code-on-test-failure"
        " --event-handlers console_direct+"
    )
    return Commands(
        static={"build": _BUILD},
        tests={"test": f"{_BUILD} && . install/setup.sh && {test}"},
        results=("build/*/test_results/**/*.xml", "build/*/pytest.xml"),
    )


ROS = Language("ROS 2", ("package.xml",), _commands, scope="repository", exclusive=True)
