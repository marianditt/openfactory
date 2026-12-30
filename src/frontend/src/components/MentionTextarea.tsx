// A text field that suggests the agents of the run after an @.

import { useId, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { cn } from "../lib/cn";
import { agentLabel } from "../lib/format";
import { nameBeingTyped } from "../lib/mentions";
import { Textarea } from "./ui/input";

/** Whether a word of the agent's name starts like this, and more of it is to come. */
function fits(agent: string, typed: string): boolean {
  return agent !== typed && `_${agent}`.includes(`_${typed}`);
}

/** The agents that fit the name before the cursor, and choosing one of them. */
function useSuggestions(value: string, onChange: (value: string) => void, agents: string[]) {
  const field = useRef<HTMLTextAreaElement>(null);
  const [cursor, setCursor] = useState(0);
  const [active, setActive] = useState(0);
  // Where Escape closed the list; typing on opens it again.
  const [closedAt, setClosedAt] = useState<number | null>(null);

  const typed = closedAt === cursor ? null : nameBeingTyped(value, cursor);
  const found = typed === null ? [] : agents.filter((agent) => fits(agent, typed));

  const choose = (agent: string) => {
    const start = cursor - (typed ?? "").length;
    const end = start + agent.length + 1;
    // One space follows, also when the text goes on with one.
    onChange(`${value.slice(0, start)}${agent} ${value.slice(cursor).replace(/^ /, "")}`);
    setCursor(end);
    // After React has written the new text, which moves the cursor to its end.
    requestAnimationFrame(() => {
      field.current?.focus();
      field.current?.setSelectionRange(end, end);
    });
  };

  const follow = () => {
    setCursor(field.current?.selectionStart ?? 0);
    setActive(0);
  };

  /** Whether the key was for the list. */
  const press = (key: string): boolean => {
    if (found.length === 0) return false;
    if (key === "ArrowDown") setActive((active + 1) % found.length);
    else if (key === "ArrowUp") setActive((active + found.length - 1) % found.length);
    else if (key === "Enter" || key === "Tab") choose(found[active]);
    else if (key === "Escape") setClosedAt(cursor);
    else return false;
    return true;
  };

  return { field, found, active, choose, follow, press };
}

function Suggestions({
  id,
  agents,
  active,
  onChoose,
}: {
  id: string;
  agents: string[];
  active: number;
  onChoose: (agent: string) => void;
}) {
  return (
    <ul
      id={id}
      role="listbox"
      aria-label="Agents"
      className="mt-1 flex flex-wrap gap-1 rounded-lg border border-midnight-600/60 bg-midnight-950/90 p-1"
    >
      {agents.map((agent, index) => (
        <li
          key={agent}
          id={`${id}-${index}`}
          role="option"
          aria-selected={index === active}
          // Before the text field loses the focus.
          onMouseDown={(event) => {
            event.preventDefault();
            onChoose(agent);
          }}
          className={cn(
            "cursor-pointer rounded-md px-2 py-1 text-xs",
            index === active ? "bg-glow/15 text-ink" : "text-ink-muted hover:text-ink",
          )}
        >
          @{agentLabel(agent)}
        </li>
      ))}
    </ul>
  );
}

export function MentionTextarea({
  value,
  onChange,
  onSubmit,
  agents,
  label,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  /** On Cmd/Ctrl + Enter. */
  onSubmit?: () => void;
  agents: string[];
  label: string;
  placeholder: string;
}) {
  const id = useId();
  const { field, found, active, choose, follow, press } = useSuggestions(value, onChange, agents);

  const onKeyDown = (event: KeyboardEvent) => {
    const submits = (event.metaKey || event.ctrlKey) && event.key === "Enter" && onSubmit;
    if (submits) onSubmit();
    if (submits || press(event.key)) event.preventDefault();
  };

  return (
    <>
      <Textarea
        ref={field}
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
          follow();
        }}
        onClick={follow}
        onKeyDown={onKeyDown}
        rows={2}
        aria-label={label}
        aria-autocomplete="list"
        aria-controls={found.length > 0 ? id : undefined}
        aria-activedescendant={found.length > 0 ? `${id}-${active}` : undefined}
        placeholder={placeholder}
        className="border-midnight-600/60 bg-midnight-950/70 text-xs"
      />
      {found.length > 0 && (
        <Suggestions id={id} agents={found} active={active} onChoose={choose} />
      )}
    </>
  );
}
