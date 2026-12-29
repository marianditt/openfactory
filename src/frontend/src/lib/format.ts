export function shortId(id: string): string {
  return id.replace(/^run_/, "").slice(0, 8);
}

export function relativeTime(value: string): string {
  const then = new Date(value).getTime();
  const seconds = Math.round((Date.now() - then) / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  return `${days}d ago`;
}

export function clockTime(value: string): string {
  return new Date(value).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

/** An agent's name as people read it: `plan_reviewer` is the "plan reviewer". */
export function agentLabel(name: string): string {
  return name.replaceAll("_", " ");
}

/** The same at the start of a heading or label: "Plan reviewer". */
export function agentTitle(name: string): string {
  const label = agentLabel(name);
  return label.charAt(0).toUpperCase() + label.slice(1);
}

export function truncate(value: string, length: number): string {
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}

export function shortSha(sha: string | null): string {
  return sha ? sha.slice(0, 7) : "";
}

/** When something in the future happens: a time today, else day and time. */
export function until(value: string): string {
  const date = new Date(value);
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (date.getTime() <= Date.now()) return "now";
  if (date.toDateString() === new Date().toDateString()) return `at ${time}`;
  return `on ${date.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} at ${time}`;
}
