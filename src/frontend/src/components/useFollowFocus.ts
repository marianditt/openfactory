// Follows the run down the page, until the reader takes over.
import { useCallback, useEffect, useRef, useState } from "react";
import type { PipelineSpec } from "../lib/pipeline";

// Keys that scroll the page by hand. Pressed inside a control they belong
// to that control instead (Space on a button clicks it), so those never
// count as browsing.
const NAVIGATION_KEYS = new Set([
  "ArrowUp",
  "ArrowDown",
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

/**
 * Any deliberate scroll — wheel, touch, or a navigation key outside a control
 * — means the reader is browsing; the run stops moving the page for them until
 * they ask to follow again.
 */
export function useStopOnBrowsing(setAutoFollow: (follow: boolean) => void) {
  useEffect(() => {
    const stop = () => setAutoFollow(false);
    const onKey = (event: KeyboardEvent) => {
      if (!NAVIGATION_KEYS.has(event.key)) return;
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        target.closest("button, a, input, select, textarea, [contenteditable]")
      ) {
        return;
      }
      stop();
    };
    window.addEventListener("wheel", stop, { passive: true });
    window.addEventListener("touchmove", stop, { passive: true });
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("wheel", stop);
      window.removeEventListener("touchmove", stop);
      window.removeEventListener("keydown", onKey);
    };
  }, [setAutoFollow]);
}

/**
 * Scrolls to the focused phase while the page follows the run, and tells
 * whether that phase is on screen.
 */
export function useFollowFocus(focusId: string | null, spec: PipelineSpec) {
  const [autoFollow, setAutoFollow] = useState(true);
  useStopOnBrowsing(setAutoFollow);

  const itemRefs = useRef(new Map<string, HTMLLIElement>());
  const trackers = useRef(new Map<string, (element: HTMLLIElement | null) => void>());
  const trackItem = useCallback((id: string) => {
    let tracker = trackers.current.get(id);
    if (!tracker) {
      tracker = (element: HTMLLIElement | null) => {
        if (element) itemRefs.current.set(id, element);
        else itemRefs.current.delete(id);
      };
      trackers.current.set(id, tracker);
    }
    return tracker;
  }, []);

  useEffect(() => {
    if (!autoFollow || !focusId) return;
    itemRefs.current.get(focusId)?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  }, [autoFollow, focusId]);

  // The sticky bar appears once the focused phase is off screen.
  const [focusOnScreen, setFocusOnScreen] = useState(false);
  useEffect(() => {
    if (!focusId || typeof IntersectionObserver === "undefined") return;
    const node = itemRefs.current.get(focusId);
    if (!node) return;
    const observer = new IntersectionObserver((entries) => {
      const latest = entries[entries.length - 1];
      if (latest) setFocusOnScreen(latest.isIntersecting);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [focusId, spec]);

  return { autoFollow, setAutoFollow, trackItem, focusOnScreen };
}
