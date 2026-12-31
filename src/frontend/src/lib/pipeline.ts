// The pipeline shapes the cockpit renders. They mirror the backend graphs
// (`openfactory.automation.graph` and `openfactory.automation.plan`) node for
// node and edge for edge — every loop, skip, and decision included — so a
// human can reason about where a run stands and where it can still go.
import type { RunWorkflow } from "./types";

export interface PhaseNodeSpec {
  /** The phase that its steps have. */
  id: string;
  label: string;
  /** One muted line explaining what happens here. */
  hint: string;
  /** Other phases whose steps this node stands for, too. */
  also?: string[];
}

export interface PhaseEdgeSpec {
  from: string;
  to: string;
  /** The condition under which this transition is taken. */
  condition?: string;
}

export interface PipelineSpec {
  /** In the order they are listed. */
  nodes: PhaseNodeSpec[];
  edges: PhaseEdgeSpec[];
}

const IMPLEMENT: PipelineSpec = {
  nodes: [
    { id: "prepare", label: "Prepare", hint: "get a fresh copy of the repository" },
    {
      id: "orchestrator",
      label: "Orchestrator",
      hint: "leads the run: decides who works next and when the change is ready",
    },
    {
      id: "tester",
      label: "Tester",
      hint: "writes the tests that prove the change works, before it exists",
    },
    {
      id: "implementer",
      label: "Implementer",
      hint: "writes the code, then reports back",
    },
    {
      id: "clarify",
      label: "Clarify",
      hint: "an agent has a question — your answer goes back to whoever asked",
    },
    {
      id: "commit",
      label: "Commit",
      hint: "save the change as one commit",
    },
    { id: "rebase", label: "Rebase", hint: "combine it with the latest version of the main branch" },
    { id: "checks", label: "Checks", hint: "run the repository's checks" },
    { id: "quality", label: "Quality", hint: "check the code for complexity, duplication, and source rules" },
    {
      id: "escalation",
      label: "Escalate",
      hint: "the run needs a decision from you to go on",
    },
    { id: "tests", label: "Tests", hint: "run the repository's tests" },
    {
      id: "implementation_reviewer",
      label: "Implementation reviewer",
      hint: "reviews the change before you do",
    },
    { id: "publish", label: "Publish", hint: "open the pull request" },
    {
      id: "pr_review",
      label: "Your review",
      hint: "you approve or reject",
    },
    {
      id: "merge",
      label: "Merge",
      hint: "merged or closed, as you decided",
    },
    { id: "done", label: "Done", hint: "run complete" },
  ],
  edges: [
    // The happy path, top to bottom.
    { from: "prepare", to: "orchestrator" },
    { from: "orchestrator", to: "tester", condition: "delegates to tester" },
    { from: "orchestrator", to: "commit", condition: "delegates to commit" },
    { from: "commit", to: "rebase" },
    { from: "rebase", to: "checks" },
    { from: "checks", to: "quality", condition: "checks pass" },
    { from: "quality", to: "tests", condition: "quality passes" },
    { from: "tests", to: "implementation_reviewer", condition: "tests pass" },
    { from: "implementation_reviewer", to: "publish", condition: "approved" },
    { from: "publish", to: "pr_review" },
    { from: "pr_review", to: "merge" },
    { from: "merge", to: "done" },
    // Every other transition.
    // Both delegates always report back to the orchestrator: the result of
    // each round, or a question, is what the hub decides the next step from.
    { from: "tester", to: "orchestrator", condition: "result or question returns" },
    { from: "implementer", to: "orchestrator", condition: "result or question returns" },
    { from: "orchestrator", to: "implementer", condition: "delegates to implementer" },
    { from: "orchestrator", to: "clarify", condition: "orchestrator asks" },
    { from: "clarify", to: "orchestrator", condition: "answered → the orchestrator" },
    { from: "implementation_reviewer", to: "clarify", condition: "implementation reviewer asks" },
    { from: "clarify", to: "implementation_reviewer", condition: "answered → the implementation reviewer" },
    // A conflict or failed gate reaches the orchestrator, which chooses
    // the delegate for the next round; a delegate resolving the conflict
    // continues the rebase.
    { from: "rebase", to: "orchestrator", condition: "conflict → route back" },
    { from: "tester", to: "rebase", condition: "conflict → continue rebase" },
    { from: "implementer", to: "rebase", condition: "conflict → continue rebase" },
    { from: "checks", to: "orchestrator", condition: "fails → route back" },
    { from: "quality", to: "orchestrator", condition: "fails → route back" },
    { from: "quality", to: "escalation", condition: "fails ×N" },
    { from: "tests", to: "orchestrator", condition: "fails → route back" },
    { from: "rebase", to: "escalation", condition: "conflicts ×N" },
    { from: "checks", to: "escalation", condition: "fails ×N" },
    { from: "tests", to: "escalation", condition: "fails ×N" },
    // Repeated rejections reach the same decision the gates' repeated
    // failures and rebase conflicts do: every automatic loop-back counts
    // on one `attempts` counter, so one threshold bounds them all.
    { from: "implementation_reviewer", to: "escalation", condition: "rejected ×N" },
    // The relay's own bound: too many rounds of one delegate without a
    // commit decision ask the human instead of looping forever.
    { from: "tester", to: "escalation", condition: "rounds ×N" },
    { from: "implementer", to: "escalation", condition: "rounds ×N" },
    { from: "escalation", to: "orchestrator", condition: "continue" },
    { from: "escalation", to: "rebase", condition: "try again" },
    // A rejection loops back to the orchestrator, which decides which
    // delegate — tester, implementer, or both — addresses it.
    { from: "implementation_reviewer", to: "orchestrator", condition: "rejected → route back" },
    { from: "implementation_reviewer", to: "done", condition: "no pull requests" },
    { from: "pr_review", to: "done", condition: "no PR opened" },
  ],
};

const PLAN: PipelineSpec = {
  nodes: [
    { id: "prepare", label: "Prepare", hint: "get a fresh copy of the repository" },
    { id: "interview", label: "Interview", hint: "the planner refines the idea with you" },
    {
      id: "clarify",
      label: "Clarify",
      hint: "a question or your revision notes — your answer goes back to whoever asked",
      also: ["ask", "revise"],
    },
    { id: "plan_reviewer", label: "Plan reviewer", hint: "checks the plan is ready" },
    { id: "escalation", label: "Escalation", hint: "you decide when the review fails" },
    { id: "confirm", label: "Confirm", hint: "you approve the plan" },
    { id: "file", label: "File", hint: "create the issues on GitHub" },
    { id: "done", label: "Done", hint: "run complete" },
  ],
  edges: [
    { from: "prepare", to: "interview" },
    { from: "interview", to: "plan_reviewer", condition: "plan proposed" },
    { from: "plan_reviewer", to: "confirm", condition: "approved" },
    { from: "plan_reviewer", to: "interview", condition: "rejected" },
    { from: "plan_reviewer", to: "escalation", condition: "review fails" },
    { from: "escalation", to: "interview", condition: "continue after rejections" },
    { from: "escalation", to: "plan_reviewer", condition: "continue" },
    { from: "confirm", to: "file", condition: "file the issues" },
    { from: "file", to: "done" },
    { from: "interview", to: "clarify", condition: "planner asks" },
    { from: "clarify", to: "interview", condition: "answered" },
    { from: "plan_reviewer", to: "clarify", condition: "needs an answer" },
    { from: "clarify", to: "plan_reviewer", condition: "back to the review" },
    { from: "confirm", to: "clarify", condition: "keep refining" },
    { from: "confirm", to: "interview", condition: "keep refining, with a remark" },
  ],
};

const PIPELINES: Record<RunWorkflow, PipelineSpec> = {
  implement: IMPLEMENT,
  plan: PLAN,
};

export function pipelineFor(workflow: RunWorkflow | undefined): PipelineSpec {
  return PIPELINES[workflow ?? "implement"];
}

/** The node that shows the steps of a phase. */
export function nodeOf(spec: PipelineSpec, phase: string): PhaseNodeSpec | undefined {
  return spec.nodes.find((node) => node.id === phase || node.also?.includes(phase));
}
