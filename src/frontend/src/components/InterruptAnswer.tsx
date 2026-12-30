// The inputs an interrupt card answers with.

import { Loader2, Send } from "lucide-react";
import type { Interrupt } from "../lib/types";
import { agentLabel } from "../lib/format";
import { SUBMIT_KEY } from "../lib/platform";
import { Button } from "./ui/button";
import { Textarea } from "./ui/input";
import { stringField, stringsOf } from "./interruptFields";
import { SubmitTextarea } from "./SubmitTextarea";

/** Where the remark beside a decision goes. */
const REMARK_HINTS: Partial<Record<Interrupt["kind"], string>> = {
  pr_review:
    "Posted as a comment on the pull request. It does not change the code: approving merges it right away.",
  plan_confirm: "Added to every issue you file, or used as your feedback when you keep refining.",
  escalation: "Goes to the next agent that decides how the run continues.",
  blocked: "Goes to the next agent that decides how the run continues.",
};

export function RemarkField({
  kind,
  value,
  onChange,
}: {
  kind: Interrupt["kind"];
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="mt-2.5">
      <Textarea
        value={value}
        onChange={(event) => onChange(event.target.value)}
        rows={2}
        aria-label="Remark"
        placeholder="Add a remark (optional)…"
        className="border-midnight-600/60 bg-midnight-950/70 text-xs"
      />
      <p className="mt-1 text-xs leading-relaxed text-ink-faint">{REMARK_HINTS[kind]}</p>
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
  return (
    <div className="mt-2.5">
      <SubmitTextarea
        value={value}
        onChange={onChange}
        onSubmit={onSubmit}
        rows={2}
        placeholder={asker ? `Answer the ${agentLabel(asker)}…` : "Answer the agent…"}
        className="border-midnight-600/60 bg-midnight-950/70 text-xs"
      />
      <div className="mt-2 flex items-center justify-between gap-2">
        <span className="hidden text-xs text-ink-faint sm:inline">{SUBMIT_KEY} + Enter to send</span>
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
