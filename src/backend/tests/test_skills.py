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
    assert "OPENFACTORY_RESULT:" in AGENT_SKILLS[AgentRole.IMPLEMENTER]


def test_default_skill_is_self_contained() -> None:
    """The skill carries everything the agent needs — including the exact
    result-protocol shapes — and never defers to another document."""
    for skill in (AGENT_SKILLS[AgentRole.IMPLEMENTER], AGENT_SKILLS[AgentRole.PLANNER]):
        assert "OPENFACTORY_RESULT:" in skill
        assert "see the" not in skill
        assert "agent definition" not in skill
    assert '"status":"done"' in AGENT_SKILLS[AgentRole.IMPLEMENTER]
    # The delegates never report changed files: the factory derives them
    # from the workspace, so the protocol carries the summary alone.
    assert '"changed_files"' not in AGENT_SKILLS[AgentRole.IMPLEMENTER]
    # The derivation fact lives once, in Report back.
    assert "The factory derives your changed files" in " ".join(
        AGENT_SKILLS[AgentRole.IMPLEMENTER].split()
    )
    assert '"status":"question"' in AGENT_SKILLS[AgentRole.IMPLEMENTER]


def test_planner_skill_sets_the_planning_policy() -> None:
    assert "planner" in AGENT_SKILLS[AgentRole.PLANNER].lower()
    # The interview asks one focused question and stops when nothing
    # material is missing.
    assert "one focused question" in AGENT_SKILLS[AgentRole.PLANNER]
    assert "never modify, commit, or push" in AGENT_SKILLS[AgentRole.PLANNER]
    # The plan balances item count against item complexity: few simple items.
    skill = " ".join(AGENT_SKILLS[AgentRole.PLANNER].split())
    assert "few simple items" in skill
    # The result protocol carries the structured plan.
    assert '"goal_title"' in skill
    assert '"plan"' in skill
    assert '"items"' in skill
    assert '"contribution"' in skill
    # And it explains how the fields become the filed issues.
    assert "tracker label" in skill
    assert re.search(r"\bScope\b", skill)
    assert "in-scope section" not in skill


def test_the_plan_reviewer_skill_asks_for_a_boolean_verdict() -> None:
    assert '"approved"' in AGENT_SKILLS[AgentRole.PLAN_REVIEWER]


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
        assert "OPENFACTORY_RESULT:" in skill
        assert "see the" not in skill
        assert "agent definition" not in skill
        assert "no-op" not in skill.lower()
        assert "noop" not in skill.lower()


def test_the_relay_skills_set_their_role_contracts() -> None:
    orchestrator = " ".join(AGENT_SKILLS[AgentRole.ORCHESTRATOR].split())
    tester = " ".join(AGENT_SKILLS[AgentRole.TESTER].split())
    implementation_reviewer = " ".join(AGENT_SKILLS[AgentRole.IMPLEMENTATION_REVIEWER].split())

    assert "route and relay only" in orchestrator.lower()
    # The provenance rule: briefs pass along and sharpen what already
    # exists — requirements, implementation, and tests are never the hub's
    # to invent.
    assert "it never adds requirements, implementation, or tests of your own" in orchestrator
    assert "organize, extract, and sharpen" in orchestrator.lower()
    assert "delegate" in orchestrator.lower()
    assert "one question per round" in orchestrator
    assert '"role"' in orchestrator
    assert '"brief"' in orchestrator
    assert "tester" in orchestrator and "implementer" in orchestrator
    # The three-way routing: commit is the relay's completion signal, and
    # it is unavailable while a rebase conflict is unresolved.
    assert '"commit"' in orchestrator
    assert '"mr_title"' in orchestrator
    assert "not available while a conflict is unresolved" in orchestrator
    # The decision is a closed option set: the line is the entire final
    # message, an unusable line is corrected once in-session, and a
    # persistent breach escalates instead of failing the run.
    assert "exactly one of three routings" in orchestrator
    assert "entire final message" in orchestrator
    assert "one correction round" in orchestrator
    assert "escalates to the human" in orchestrator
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
    assert '"changed_files"' not in tester
    assert "you never report them" in tester

    assert "authoritative" in implementation_reviewer
    # The human's answers amend the prompt, and nothing else can.
    assert "the answer wins" in implementation_reviewer
    assert "counts only if an answer says so" in implementation_reviewer
    # It asks instead of repeating a rejection only the human can settle.
    assert "Ask instead of rejecting when only the human can settle the point" in implementation_reviewer
    assert "Do not reject for it again: ask" in implementation_reviewer
    assert "one question per round" in implementation_reviewer
    assert '"approved"' in implementation_reviewer
    assert '"tester"' in implementation_reviewer
    assert '"implementer"' in implementation_reviewer
    assert "never reject without naming what must change" in implementation_reviewer
    # The verdict is a closed option set with the same correction round
    # and human escalation as the relay's decision.
    assert "entire final message" in implementation_reviewer
    assert "one correction round" in implementation_reviewer
    assert "escalates to the human" in implementation_reviewer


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
    assert "never paste source content into its brief" in orchestrator
    assert "a helper that nothing but tests uses" in orchestrator
    assert "never say that tests need it" in orchestrator
    assert "build it exactly" in skills[AgentRole.IMPLEMENTER]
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
    assert "`orchestrator/gates/`" in skill
