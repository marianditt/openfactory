import { cn } from "../lib/cn";
import { segmentColor } from "./phaseStates";
import { STATE_STYLES } from "./phaseStyles";
import { CardDetails, CardHeader, panelIdOf } from "./TimelineCard";
import type { TimelineItemProps } from "./timelineTypes";

export function TimelineItem(props: TimelineItemProps) {
  const { node, runtime, nextRuntime, open, focused, latest, isLast, track } = props;
  const state = runtime.state;

  return (
    <li
      ref={track}
      aria-current={focused ? "step" : undefined}
      className="relative pb-2.5 last:pb-0"
    >
      {!isLast && (
        <span
          aria-hidden
          className="absolute bottom-[-22px] left-[13px] top-[23px] w-[2px] rounded-full transition-colors duration-300"
          style={{ backgroundColor: segmentColor(nextRuntime, latest) }}
        />
      )}
      <div className="flex items-start gap-2">
        <span aria-hidden className="relative h-7 w-7 shrink-0">
          <span
            className={cn(
              "absolute left-1/2 top-[12px] h-2.5 w-2.5 -translate-x-1/2 rounded-full border transition-all duration-300",
              STATE_STYLES[state].marker,
            )}
          />
        </span>
        <div
          className={cn(
            "min-w-0 flex-1 rounded-xl border transition-all duration-300",
            STATE_STYLES[state].card,
          )}
        >
          <CardHeader {...props} />
          {/* The region the control discloses. It keeps its id even when
              folded, so `aria-controls` always resolves; the details
              themselves exist only while open. */}
          <div id={panelIdOf(node.id)}>{open && <CardDetails {...props} />}</div>
        </div>
      </div>
    </li>
  );
}
