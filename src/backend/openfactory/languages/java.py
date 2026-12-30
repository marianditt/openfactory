"""Java and Kotlin projects, built by Maven or Gradle."""

from __future__ import annotations

from .base import Commands, Language, Project


def _maven(project: Project) -> Commands:
    maven = ("sh ./mvnw" if project.has("mvnw") else "mvn") + " -B -ntp"
    return Commands(
        static={"compile": f"{maven} test-compile"},
        # `verify` also runs the integration tests and the project's own checks.
        tests={"verify": f"{maven} verify"},
        results=("**/target/surefire-reports/TEST-*.xml", "**/target/failsafe-reports/TEST-*.xml"),
    )


def _gradle(project: Project) -> Commands:
    gradle = ("sh ./gradlew" if project.has("gradlew") else "gradle") + " --no-daemon --continue"
    return Commands(
        static={"check": f"{gradle} check -x test"},
        tests={"test": f"{gradle} test"},
        results=("**/build/test-results/**/TEST-*.xml",),
    )


MAVEN = Language("Java (Maven)", ("pom.xml",), _maven, scope="outermost")
GRADLE = Language(
    "Java and Kotlin (Gradle)",
    ("settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"),
    _gradle,
    scope="outermost",
)
