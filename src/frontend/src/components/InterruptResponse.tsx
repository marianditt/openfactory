// How one interrupt is answered, and sending the answer.

import { useState } from "react";
import type { FindingRef, Interrupt, QualityGrant } from "../lib/types";
import { useRespond } from "../hooks/useRuns";
import { QualityGrantForm } from "./QualityGrantForm";
import { AnswerBox, Choices, RemarkField } from "./InterruptAnswer";
import { listField } from "./interruptFields";

/** The answer and remark a card is composing, and how they are sent. */
function useInterruptResponse(interrupt: Interrupt) {
  const [answer, setAnswer] = useState("");
  const [remark, setRemark] = useState("");
  const respond = useRespond(interrupt.run_id);

  const clear = () => {
    setAnswer("");
    setRemark("");
  };

  const submit = (value: string, exceptions?: QualityGrant) => {
    const response = value.trim();
    if (!response || respond.isPending) return;
    const prompt = remark.trim() || undefined;
    respond.mutate(
      { interruptId: interrupt.id, response, prompt, exceptions },
      { onSuccess: clear },
    );
  };

  return { answer, setAnswer, remark, setRemark, respond, submit };
}

export function InterruptResponse({ interrupt }: { interrupt: Interrupt }) {
  const { answer, setAnswer, remark, setRemark, respond, submit } =
    useInterruptResponse(interrupt);
  // A decision is answered with one of its defined choices, never with text
  // that could be read into an action. The remark rides beside the choice.
  const isQuestion = interrupt.kind === "agent_question" || interrupt.kind === "clarify";
  // A quality escalation lists the findings the human may except.
  const findings = (
    interrupt.kind === "escalation" ? listField(interrupt, "findings") : []
  ) as FindingRef[];

  return (
    <>
      {!isQuestion && <RemarkField interrupt={interrupt} value={remark} onChange={setRemark} />}

      {findings.length > 0 && (
        <QualityGrantForm
          findings={findings}
          disabled={respond.isPending}
          onGrant={(exceptions) => submit("Continue", exceptions)}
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
        <Choices interrupt={interrupt} disabled={respond.isPending} onChoose={(choice) => submit(choice)} />
      )}

      {respond.error && (
        <p className="mt-1.5 text-xs text-rose-300">{(respond.error).message}</p>
      )}
    </>
  );
}
