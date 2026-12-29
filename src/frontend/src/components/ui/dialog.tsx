import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import { cn } from "../../lib/cn";
import { Button, type ButtonProps } from "./button";

/** A modal window, centered whatever spacing its parent sets. The browser keeps the focus inside and closes it on Escape. */
export function Dialog({
  title,
  children,
  onClose,
  className,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  className?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialog}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      className={cn(
        "surface !m-auto w-[calc(100vw-1.5rem)] max-w-md p-0 text-ink backdrop:bg-void/80 backdrop:backdrop-blur-sm",
        className,
      )}
    >
      <div className="flex items-center gap-3 border-b border-midnight-700/50 px-4 py-3">
        <h2 className="min-w-0 flex-1 text-sm font-semibold">{title}</h2>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close"
          className="-my-2 -mr-2 flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-ink-faint transition hover:text-ink sm:m-0 sm:h-6 sm:w-6"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="p-4">{children}</div>
    </dialog>
  );
}

/** Asks before something that costs, changes, or deletes. */
export function ConfirmDialog(props: {
  title: string;
  children: ReactNode;
  confirm: string;
  variant?: ButtonProps["variant"];
  onConfirm: () => void;
  onClose: () => void;
}) {
  const { title, children, confirm, variant = "primary", onConfirm, onClose } = props;
  return (
    <Dialog title={title} onClose={onClose}>
      <div className="text-[13px] leading-relaxed text-ink-muted">{children}</div>
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="ghost" size="sm" className="h-11 sm:h-8" onClick={onClose}>
          Cancel
        </Button>
        <Button
          variant={variant}
          size="sm"
          className="h-11 min-w-24 sm:h-8 sm:min-w-0"
          onClick={() => {
            onConfirm();
            onClose();
          }}
        >
          {confirm}
        </Button>
      </div>
    </Dialog>
  );
}
