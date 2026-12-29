import { useCallback, useEffect, useRef, useState } from "react";

/** Which phase cards are open: the focused one opens itself. */
export function useDisclosures(focusId: string | null) {
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const lastFocus = useRef<string | null>(null);
  useEffect(() => {
    if (lastFocus.current === focusId) return;
    lastFocus.current = focusId;
    // A new focus re-opens the phase the run stands on and folds the cards
    // the reader flipped through back to their resting state.
    setOverrides((previous) => (Object.keys(previous).length > 0 ? {} : previous));
  }, [focusId]);

  const isOpen = useCallback(
    (id: string) => overrides[id] ?? id === focusId,
    [overrides, focusId],
  );
  const toggle = useCallback(
    (id: string) => {
      setOverrides((previous) => ({ ...previous, [id]: !(previous[id] ?? id === focusId) }));
    },
    [focusId],
  );

  return { isOpen, toggle };
}
