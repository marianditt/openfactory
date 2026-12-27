import { useEffect, useRef, useState } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { WebLinksAddon } from "@xterm/addon-web-links";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { signInUrl } from "../lib/api";
import type { Account, SignInState } from "../lib/types";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";

const LOST: SignInState = {
  state: "failed",
  message: "The connection to the factory was lost. Please try again.",
};

function openLink(_event: MouseEvent, url: string) {
  window.open(url, "_blank", "noopener,noreferrer");
}

function Progress({ progress, label }: { progress: SignInState; label: string }) {
  if (progress.state === "connected")
    return (
      <p role="status" className="flex items-center gap-2 text-[13px] text-emerald-300">
        <CheckCircle2 className="h-4 w-4" /> {label} is connected.
      </p>
    );
  if (progress.state === "failed")
    return (
      <p role="alert" className="flex items-start gap-2 text-[13px] text-rose-300">
        <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
        {progress.message ?? "The sign-in was not completed. Please try again."}
      </p>
    );
  if (progress.state === "ready")
    return (
      <p role="status" className="text-[13px] leading-relaxed text-ink-muted">
        Click the link to open the sign-in page, and paste the code here if you get one. If there is a
        list, choose with the arrow keys and Enter. What you enter goes straight to {label} and is
        not stored by OpenFactory.
      </p>
    );
  return (
    <p role="status" className="flex items-center gap-2 text-[13px] text-ink-muted">
      <Loader2 className="h-4 w-4 animate-spin" />
      {progress.state === "preparing"
        ? "Preparing the sign-in. The first time takes about a minute."
        : "Checking your account and choosing models…"}
    </p>
  );
}

/** The provider's own sign-in, shown as it is. Nothing typed here is kept. */
function SignInSession({
  account,
  method,
  onProgress,
}: {
  account: string;
  method: string;
  onProgress: (progress: SignInState) => void;
}) {
  const screen = useRef<HTMLDivElement>(null);
  const report = useRef(onProgress);
  useEffect(() => {
    report.current = onProgress;
  });

  useEffect(() => {
    const terminal = new Terminal({
      cursorBlink: true,
      fontSize: 13,
      linkHandler: { activate: openLink },
      theme: { background: "#050912", foreground: "#e7ebf7" },
    });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.loadAddon(new WebLinksAddon(openLink));
    terminal.open(screen.current!);
    // Leave copy and paste to the browser, as on any other page.
    terminal.attachCustomKeyEventHandler((event) => {
      const key = event.key.toLowerCase();
      const command = event.ctrlKey || event.metaKey;
      return !(command && (key === "v" || (key === "c" && terminal.hasSelection())));
    });

    const socket = new WebSocket(signInUrl(account, method));
    socket.binaryType = "arraybuffer";
    let finished = false;
    const send = (message: object) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
    };
    const resize = () => {
      fit.fit();
      send({ columns: terminal.cols, rows: terminal.rows });
    };
    socket.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
      if (typeof event.data !== "string") {
        terminal.write(new Uint8Array(event.data));
        return;
      }
      const progress = JSON.parse(event.data) as SignInState;
      finished = progress.state === "connected" || progress.state === "failed";
      report.current(progress);
      if (progress.state === "ready") {
        resize();
        terminal.focus();
      }
    };
    socket.onclose = () => {
      if (!finished) report.current(LOST);
    };
    terminal.onData((input) => send({ input }));
    window.addEventListener("resize", resize);

    return () => {
      finished = true;
      window.removeEventListener("resize", resize);
      socket.close();
      terminal.dispose();
    };
  }, [account, method]);

  return (
    <div
      ref={screen}
      className="h-[min(420px,55vh)] overflow-hidden rounded-lg border border-midnight-700/60 bg-midnight-950 p-2"
    />
  );
}

export default function SignInWindow({
  account,
  onConnected,
  onClose,
}: {
  account: Account;
  onConnected: () => void;
  onClose: () => void;
}) {
  const [progress, setProgress] = useState<SignInState>({ state: "preparing" });
  const [attempt, setAttempt] = useState(1);
  const methods = account.login_methods;
  const [method, setMethod] = useState(methods.length === 1 ? methods[0] : null);
  const ended = progress.state === "connected" || progress.state === "failed";

  if (method === null)
    return (
      <Dialog title={`Connect ${account.label}`} onClose={onClose}>
        <p className="text-[13px] text-ink-muted">How do you want to sign in?</p>
        <div className="mt-3 grid gap-2">
          {methods.map((name) => (
            <Button key={name} variant="outline" onClick={() => setMethod(name)}>
              {name}
            </Button>
          ))}
        </div>
      </Dialog>
    );

  return (
    <Dialog title={`Connect ${account.label}`} onClose={onClose} className="max-w-3xl">
      <div className="space-y-3">
        <Progress progress={progress} label={account.label} />
        {progress.state !== "connected" && (
          <SignInSession
            key={attempt}
            account={account.name}
            method={method}
            onProgress={(next) => {
              setProgress(next);
              if (next.state === "connected") onConnected();
            }}
          />
        )}
        {ended && (
          <div className="flex justify-end gap-2">
            {progress.state === "failed" && (
              <Button
                size="sm"
                variant="primary"
                onClick={() => {
                  setProgress({ state: "preparing" });
                  setAttempt((value) => value + 1);
                }}
              >
                Try again
              </Button>
            )}
            <Button size="sm" variant={progress.state === "failed" ? "ghost" : "primary"} onClick={onClose}>
              {progress.state === "failed" ? "Close" : "Done"}
            </Button>
          </div>
        )}
      </div>
    </Dialog>
  );
}
