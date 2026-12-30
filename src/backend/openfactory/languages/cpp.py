"""C and C++ projects, built by CMake."""

from __future__ import annotations

from .base import RESULTS, Commands, Language, Project

_BUILD_DIR = "openfactory-build"
_BUILD = (
    f"cmake -S . -B {_BUILD_DIR} -DCMAKE_EXPORT_COMPILE_COMMANDS=ON"
    f' && cmake --build {_BUILD_DIR} --parallel "$(nproc)"'
)


def _commands(project: Project) -> Commands:
    static = {"build": _BUILD}
    if project.has(".clang-tidy"):
        static["clang-tidy"] = f"run-clang-tidy -quiet -p {_BUILD_DIR}"
    ctest = f'ctest --test-dir {_BUILD_DIR} --output-on-failure --output-junit "$PWD/{RESULTS}"'
    return Commands(static=static, tests={"ctest": f"{_BUILD} && {ctest}"})


CPP = Language("C and C++", ("CMakeLists.txt",), _commands, scope="outermost")
