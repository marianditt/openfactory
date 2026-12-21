import { forwardRef } from "react";
import { cn } from "../../lib/cn";

export const Input = forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        "h-9 w-full rounded-lg border border-midnight-600/70 bg-midnight-900/80 px-3 text-sm text-ink shadow-[inset_0_1px_0_rgba(255,255,255,0.03)] transition placeholder:text-ink-faint hover:border-midnight-500/80 focus:border-glow/50 focus:outline-none focus:ring-2 focus:ring-glow/20",
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = "Input";

export const Textarea = forwardRef<
  HTMLTextAreaElement,
  React.TextareaHTMLAttributes<HTMLTextAreaElement>
>(({ className, ...props }, ref) => (
  <textarea
    ref={ref}
    className={cn(
      "w-full resize-none rounded-lg border border-midnight-600/70 bg-midnight-900/80 px-3 py-2.5 text-sm leading-relaxed text-ink shadow-[inset_0_1px_0_rgba(255,255,255,0.03)] transition placeholder:text-ink-faint hover:border-midnight-500/80 focus:border-glow/50 focus:outline-none focus:ring-2 focus:ring-glow/20",
      className,
    )}
    {...props}
  />
));
Textarea.displayName = "Textarea";
