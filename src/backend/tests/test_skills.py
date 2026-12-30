"""The built-in skills: self-contained, neutral, and true to each role."""

import re

from openfactory.agents.base import AgentRole
from openfactory.agents.skills import AGENT_DESCRIPTIONS, AGENT_SKILLS


def test_default_implementer_skill_sets_the_factory_policy() -> None:
    skill = " ".join(AGENT_SKILLS[AgentRole.IMPLEMENTER].split())
    assert "OpenFactory" in AGENT_SKILLS[AgentRole.IMPLEMENTER]
    assert "Write professionally and concisely" in AGENT_SKILLS[AgentRole.IMPLEMENTER]
    assert "Do **not** run static checks" in AGENT_SKILLS[AgentRole.IMPLEMENTER]
    assert "The tests are the tester's" in skill
    assert "outside your view" in skill


def test_the_factory_derives_the_changed_files() -> None:
    for role in (AgentRole.IMPLEMENTER, AgentRole.TESTER):
        assert "never report them" in " ".join(AGENT_SKILLS[role].split())


def test_the_tools_alone_describe_the_format_of_a_message() -> None:
    """A second description could contradict the first."""
    for skill in AGENT_SKILLS.values():
        assert "exactly one call of the tools the run prompt names" in " ".join(skill.split())
        assert "OPENFACTORY_RESULT" not in skill
        assert '":' not in skill


def test_planner_skill_sets_the_planning_policy() -> None:
    assert "planner" in AGENT_SKILLS[AgentRole.PLANNER].lower()
    # The interview asks one focused question and stops when nothing
    # material is missing.
    assert "one focused question" in AGENT_SKILLS[AgentRole.PLANNER]
    assert "never modify, commit, or push" in AGENT_SKILLS[AgentRole.PLANNER]
    # The plan balances item count against item complexity: few simple items.
    skill = " ".join(AGENT_SKILLS[AgentRole.PLANNER].split())
    assert "few simple tasks" in skill
    # It explains what becomes of the plan.
    assert "Each task becomes one issue" in skill
    assert re.search(r"\bScope\b", skill)


def test_every_factory_agent_has_a_self_contained_skill() -> None:
    role_names = {
        "implementer": "coding agent",
        "orchestrator": "orchestrator",
        "tester": "tester",
        "implementation_reviewer": "implementation_reviewer",
        "planner": "planner",
        "plan_reviewer": "plan reviewer",
    }
    for name, skill in AGENT_SKILLS.items():
        assert role_names[name] in skill.lower()
        assert "see the" not in skill
        assert "agent definition" not in skill
        assert "no-op" not in skill.lower()
        assert "noop" not in skill.lower()


def test_the_relay_skills_set_their_role_contracts() -> None:
    orchestrator = " ".join(AGENT_SKILLS[AgentRole.ORCHESTRATOR].split())
    tester = " ".join(AGENT_SKILLS[AgentRole.TESTER].split())
    implementation_reviewer = " ".join(AGENT_SKILLS[AgentRole.IMPLEMENTATION_REVIEWER].split())

    assert "route and relay only" in orchestrator.lower()
    # The provenance rule: tasks pass along and sharpen what already
    # exists — requirements, implementation, and tests are never the hub's
    # to invent.
    assert "it never adds requirements, implementation, or tests of your own" in orchestrator
    assert "organize, extract, and sharpen" in orchestrator.lower()
    assert "delegate" in orchestrator.lower()
    assert "one question per round" in orchestrator
    assert "tester" in orchestrator and "implementer" in orchestrator
    assert "`send_task` to the tester" in orchestrator
    assert "`send_commit`" in orchestrator
    assert "Have the conflict resolved first" in orchestrator
    # It alone decides which files are tests, through the factory's tool.
    for role, skill in AGENT_SKILLS.items():
        owner = role == AgentRole.ORCHESTRATOR
        assert ("set_test_globs" in skill) is owner
        assert ("The test globs are the one exception" in skill) is owner
    # The human's escalation note arrives like an answer.
    assert "note for you" in orchestrator

    assert "only at the run's declared test paths" in tester
    assert "bulk_files" in tester
    assert "would falsify" in tester
    for delegate in (tester, AGENT_SKILLS[AgentRole.IMPLEMENTER]):
        assert "Ask the **orchestrator**, never the human" in delegate
        assert "one question" in delegate
    assert "The tester and the implementer ask you, never the human" in orchestrator
    # The tester never reports changed files: the factory derives them.
    assert "you never report them" in tester

    assert "authoritative" in implementation_reviewer
    # The human's answers amend the prompt, and nothing else can.
    assert "the answer wins" in implementation_reviewer
    assert "counts only if an answer says so" in implementation_reviewer
    # It asks instead of repeating a rejection only the human can settle.
    assert "Ask instead of rejecting when only the human can settle the point" in implementation_reviewer
    assert "Do not reject for it again: ask" in implementation_reviewer
    assert "one question per round" in implementation_reviewer
    assert "There is no conditional approval" in implementation_reviewer
    assert "each for the delegate whose work it is" in implementation_reviewer


def test_no_skill_names_a_harness_provider_or_model() -> None:
    """Every agent works by the same rules, whichever program and model runs it."""
    names = r"opencode|claude|anthropic|openai|\bgo\b plan|big.pickle|opus|sonnet|haiku|gpt"
    for role, skill in AGENT_SKILLS.items():
        assert not re.search(names, skill + AGENT_DESCRIPTIONS[role], re.IGNORECASE)


def test_the_orchestrator_decides_the_interface_between_the_delegates() -> None:
    skills = {role: " ".join(AGENT_SKILLS[role].split()) for role in AGENT_SKILLS}
    orchestrator = skills[AgentRole.ORCHESTRATOR]

    # Whole, also for code that does not exist yet, and the same for both.
    assert "its complete signature" in orchestrator
    assert "For what does not exist yet, you decide the names, locations, and signatures" in orchestrator
    assert "Give the implementer the same interface in the same words" in orchestrator
    # The barrier holds: no source for the tester but its own helpers, and the
    # implementer never learns what an interface is for.
    assert "never paste source content into its task" in orchestrator
    assert "a helper that nothing but tests uses" in orchestrator
    assert "never say that tests need it" in orchestrator
    assert "build them exactly" in skills[AgentRole.IMPLEMENTER]
    assert "never guess an import, a name, or a signature" in skills[AgentRole.TESTER]


def test_each_delegate_manages_its_own_tools_and_accepts_no_license() -> None:
    skills = {role: " ".join(AGENT_SKILLS[role].split()) for role in AGENT_SKILLS}
    implementer, tester = skills[AgentRole.IMPLEMENTER], skills[AgentRole.TESTER]

    assert "`mise.toml` at the repository root" in implementer
    assert "`mise.test.toml` at the repository root" in tester
    for skill in (implementer, tester):
        assert "Never accept a license for the human" in skill
    # The implementer is never told that the tests have a tool file.
    assert "mise.test.toml" not in implementer
    assert "Never name the test" in skills[AgentRole.ORCHESTRATOR]


def test_the_orchestrator_knows_that_tests_and_source_are_judged_apart() -> None:
    skill = " ".join(AGENT_SKILLS[AgentRole.ORCHESTRATOR].split())

    assert "The gate runs twice" in skill
    assert "never propose a library, helper, or constant shared between tests and source" in skill
    assert "between two services or two layers, is a good fix" in skill
    assert "by its full path from the workspace root" in skill


def test_defects_are_never_out_of_scope_and_features_never_grow() -> None:
    for role in (
        AgentRole.IMPLEMENTER,
        AgentRole.ORCHESTRATOR,
        AgentRole.TESTER,
        AgentRole.IMPLEMENTATION_REVIEWER,
    ):
        skill = " ".join(AGENT_SKILLS[role].split())
        assert "**Defects: nothing is out of scope.**" in skill
        assert "**Features: only what was asked.**" in skill
        assert "small, focused changes" not in skill


def test_the_orchestrator_reads_the_files_instead_of_asking_for_output() -> None:
    skill = " ".join(AGENT_SKILLS[AgentRole.ORCHESTRATOR].split())
    assert "never ask the human for output" in skill
    assert "`output_file` has the complete output" in skill
