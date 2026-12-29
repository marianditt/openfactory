// How one interrupt is answered, and sending the answer.

import { useState } from "react";
import type { FindingRef, Interrupt } from "../lib/types";
import { useRespond } from "../hooks/useRuns";
import { QualityGrantForm } from "./QualityGrantForm";
import { AnswerBox, Choices, NoteField } from "./InterruptAnswer";
import { fieldOf, listField } from "./interruptFields";

/** What answering sends: the note goes along only when there is one. */
function answerPayload(interruptId: string, response: string, note: string) {
  const prompt = note.trim();
  if (prompt) return { interruptId, response, prompt };
  return { interruptId, response };
}

/** The answer and note a card is composing, and how they are sent. */
function useInterruptResponse(interrupt: Interrupt) {
  const [answer, setAnswer] = useState("");
  const [note, setNote] = useState("");
  const respond = useRespond(interrupt.run_id);

  const clear = () => {
    setAnswer("");
    setNote("");
  };

  const submit = (value: string) => {
    const response = value.trim();
    if (!response || respond.isPending) return;
    respond.mutate(answerPayload(interrupt.id, response, note), { onSuccess: clear });
  };

  return { answer, setAnswer, note, setNote, respond, submit };
}

export function InterruptResponse({ interrupt }: { interrupt: Interrupt }) {
  const { answer, setAnswer, note, setNote, respond, submit } = useInterruptResponse(interrupt);
  // Deterministic decisions (`pr_review`, `escalation`, `plan_confirm`,
  // `blocked`) are
  // answered with one of their defined choices, rendered as buttons below —
  // never free text, which the backend refuses and could otherwise be read
  // into an action. Free text is reserved for the question kinds —
  // `agent_question` and the role-tagged `clarify` — where the answer is
  // consumed by the asking agent's own session rather than matched into an
  // action. The one exception beside the choices: an escalation may carry
  // an optional note, delivered to the orchestrator on Continue.
  const isQuestion = interrupt.kind === "agent_question" || interrupt.kind === "clarify";
  const isEscalation = interrupt.kind === "escalation";
  // The escalation's payload advertises the optional note field; older
  // backends never set it, and the card simply offers no field.
  const takesNote = isEscalation && fieldOf(interrupt, "prompt") === true;
  // A quality escalation lists the findings the human may except.
  const findings = (isEscalation ? listField(interrupt, "findings") : []) as FindingRef[];

  return (
    <>
      {takesNote && <NoteField value={note} onChange={setNote} />}

      {findings.length > 0 && (
        <QualityGrantForm
          findings={findings}
          disabled={respond.isPending}
          onGrant={(exceptions) =>
            respond.mutate({ interruptId: interrupt.id, response: "Continue", exceptions })
          }
        />
      )}

      {isQuestion ? (
        <AnswerBox
          interrupt={interrupt}
          value={answer}
          onChange={setAnswer}
          pending={respond.isPending}
          onSubmit={() => submit(answer)}
        />
      ) : (
        <Choices interrupt={interrupt} disabled={respond.isPending} onChoose={submit} />
      )}

      {respond.error && (
        <p className="mt-1.5 text-xs text-rose-300">{(respond.error).message}</p>
      )}
    </>
  );
}
