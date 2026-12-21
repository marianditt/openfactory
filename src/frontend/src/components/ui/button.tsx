import { forwardRef } from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/cn";

const buttonVariants = cva(
  "inline-flex select-none items-center justify-center gap-2 whitespace-nowrap rounded-lg border text-sm font-medium transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-glow/45 focus-visible:ring-offset-2 focus-visible:ring-offset-void disabled:pointer-events-none disabled:opacity-40",
  {
    variants: {
      variant: {
        primary:
          "border-glow/45 bg-gradient-to-b from-midnight-500 to-midnight-700 text-ink shadow-glow hover:from-midnight-500 hover:to-midnight-600 hover:shadow-glow-lg active:translate-y-px",
        secondary:
          "border-midnight-600/80 bg-control text-ink shadow-glow-sm hover:bg-control-hover hover:shadow-glow active:translate-y-px",
        ghost:
          "border-transparent bg-transparent text-ink-muted hover:bg-midnight-800/70 hover:text-ink",
        outline:
          "border-midnight-600/80 bg-midnight-900/40 text-ink-muted shadow-glow-sm hover:border-glow/40 hover:text-ink",
        danger:
          "border-rose-500/35 bg-rose-500/10 text-rose-300 shadow-[0_0_18px_-8px_rgba(244,63,94,0.6)] hover:bg-rose-500/20",
      },
      size: {
        sm: "h-8 px-3 text-xs",
        md: "h-10 px-4",
        lg: "h-11 px-5",
        icon: "h-9 w-9",
      },
    },
    defaultVariants: { variant: "secondary", size: "md" },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, ...props }, ref) => (
    <button
      ref={ref}
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  ),
);
Button.displayName = "Button";
