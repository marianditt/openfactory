// The inputs an interrupt card answers with.

import { Loader2, Send } from "lucide-react";
import type { Interrupt } from "../lib/types";
import { agentLabel } from "../lib/format";
import { SUBMIT_KEY } from "../lib/platform";
import { Button } from "./ui/button";
import { mentionedIn } from "../lib/mentions";
import { stringField, stringsOf } from "./interruptFields";
import { MentionTextarea } from "./MentionTextarea";

/** Where the remark beside a decision goes. */
const REMARK_HINTS: Partial<Record<Interrupt["kind"], string>> = {
  pr_review:
    "Posted as a comment on the pull request. It does not change the code: approving merges it right away.",
  plan_confirm: "Added to every issue you file, or used as your feedback when you keep refining.",
  escalation: "Goes to the next agent that decides how the run continues. Name another one with @.",
  blocked: "Goes to the next agent that decides how the run continues. Name another one with @.",
};

/** Says before sending who will not read the words that name them. */
function UnreadNote({ interrupt, value }: { interrupt: Interrupt; value: string }) {
  const agents = stringsOf(interrupt, "agents");
  const named = mentionedIn(value);
  const finished = named.filter((agent) => !agents.includes(agent));
  const notes = finished.map(
    (agent) => `The ${agentLabel(agent)} has no more steps in this run and will not read this.`,
  );
  if (interrupt.kind === "plan_confirm" && named.length > finished.length) {
    notes.push("Agents read this only when you keep refining. Filing the issues ends their work.");
  }
  return notes.map((note) => (
    <p key={note} role="status" className="mt-1 text-xs leading-relaxed text-amber-300">
      {note}
    </p>
  ));
}

export function RemarkField({
  interrupt,
  value,
  onChange,
}: {
  interrupt: Interrupt;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="mt-2.5">
      <MentionTextarea
        value={value}
        onChange={onChange}
        agents={stringsOf(interrupt, "agents")}
        label="Remark"
        placeholder="Add a remark (optional)…"
      />
      <UnreadNote interrupt={interrupt} value={value} />
      <p className="mt-1 text-xs leading-relaxed text-ink-faint">{REMARK_HINTS[interrupt.kind]}</p>
    </div>
  );
}

export function Choices({
  interrupt,
  disabled,
  onChoose,
}: {
  interrupt: Interrupt;
  disabled: boolean;
  onChoose: (choice: string) => void;
}) {
  const choices = stringsOf(interrupt, "choices");
  if (choices.length === 0) return null;
  // The backend marks which choices are destructive; the styling is defined,
  // not guessed from the label text.
  const destructive = new Set(stringsOf(interrupt, "destructive"));
  return (
    <div className="mt-2.5 flex flex-wrap gap-1.5">
      {choices.map((choice) => (
        <Button
          key={choice}
          variant={destructive.has(choice) ? "danger" : "outline"}
          size="sm"
          disabled={disabled}
          onClick={() => onChoose(choice)}
        >
          {choice}
        </Button>
      ))}
    </div>
  );
}

export function AnswerBox({
  interrupt,
  value,
  onChange,
  pending,
  onSubmit,
}: {
  interrupt: Interrupt;
  value: string;
  onChange: (value: string) => void;
  pending: boolean;
  onSubmit: () => void;
}) {
  // A clarify names who asked: the answer returns to that role's session,
  // so the input says who the human is talking to.
  const asker = stringField(interrupt, "agent");
  const label = asker ? `Answer the ${agentLabel(asker)}` : "Answer the agent";
  return (
    <div className="mt-2.5">
      <MentionTextarea
        value={value}
        onChange={onChange}
        onSubmit={onSubmit}
        agents={stringsOf(interrupt, "agents")}
        label={label}
        placeholder={`${label}…`}
      />
      <UnreadNote interrupt={interrupt} value={value} />
      <div className="mt-2 flex items-center justify-between gap-2">
        <span className="hidden text-xs text-ink-faint sm:inline">{SUBMIT_KEY} + Enter to send, @ to name an agent</span>
        <Button
          size="sm"
          variant="primary"
          className="ml-auto"
          disabled={!value.trim() || pending}
          onClick={onSubmit}
        >
          {pending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Send className="h-3.5 w-3.5" />
          )}
          Send answer
        </Button>
      </div>
    </div>
  );
}
