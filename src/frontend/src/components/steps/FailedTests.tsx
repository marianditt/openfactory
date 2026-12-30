import type { TestFailure } from "../../lib/steps";
import { PlainText } from "./PlainText";

/** The failed tests of a JUnit file, each with its message and its traceback. */
export function FailedTests({ failures }: { failures: TestFailure[] }) {
  if (failures.length === 0) return <p>No test failed.</p>;
  return (
    <ul className="space-y-1.5">
      {failures.map((failure, index) => (
        <li key={index}>
          <details>
            <summary className="cursor-pointer break-words text-rose-200">{failure.name}</summary>
            <div className="mt-1 space-y-1">
              {failure.message && <p className="whitespace-pre-wrap break-words">{failure.message}</p>}
              {failure.details && <PlainText text={failure.details} />}
            </div>
          </details>
        </li>
      ))}
    </ul>
  );
}
