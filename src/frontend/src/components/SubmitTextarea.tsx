import type { TextareaHTMLAttributes } from "react";
import { Textarea } from "./ui/input";

type SubmitTextareaProps = Omit<
  TextareaHTMLAttributes<HTMLTextAreaElement>,
  "value" | "onChange" | "onKeyDown"
> & {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
};

/** A textarea that submits on Cmd/Ctrl + Enter. */
export function SubmitTextarea({ value, onChange, onSubmit, ...props }: SubmitTextareaProps) {
  return (
    <Textarea
      value={value}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={(event) => {
        if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
          event.preventDefault();
          onSubmit();
        }
      }}
      {...props}
    />
  );
}
