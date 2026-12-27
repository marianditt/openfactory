import { lazy, Suspense, useState } from "react";
import { Loader2 } from "lucide-react";
import { useAccounts, useDisconnectAccount, useRefreshSetup } from "../../hooks/useRuns";
import { until } from "../../lib/format";
import type { Account, UsageWindow } from "../../lib/types";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { ConfirmDialog } from "../ui/dialog";
import { ErrorText } from "../ui/section";

// The terminal is large and only needed while signing in.
const SignInWindow = lazy(() => import("../SignInWindow"));

function Usage({ window }: { window: UsageWindow }) {
  const percent = Math.min(100, Math.round(window.used * 100));
  return (
    <div>
      <div className="flex justify-between gap-2 text-xs text-ink-faint">
        <span>{window.name}</span>
        <span>
          {percent}% used{window.resets_at && ` · resets ${until(window.resets_at)}`}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={window.name}
        aria-valuenow={percent}
        aria-valuemin={0}
        aria-valuemax={100}
        className="mt-1 h-1.5 overflow-hidden rounded-full bg-midnight-700"
      >
        <div
          className={percent >= 90 ? "h-full bg-amber-400" : "h-full bg-glow"}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  );
}

function AccountRow({ account, onSignIn }: { account: Account; onSignIn: () => void }) {
  const disconnect = useDisconnectAccount();
  const [asking, setAsking] = useState(false);
  return (
    <div className="space-y-3 rounded-xl border border-midnight-700/50 bg-midnight-950/40 p-3">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <p className="flex items-center gap-2 text-sm font-medium text-ink">
            {account.label}
            {account.connected && <Badge tone="success">Connected</Badge>}
          </p>
          <p className="mt-0.5 text-xs text-ink-faint">{account.description}</p>
        </div>
        {account.connected ? (
          <Button variant="outline" size="sm" disabled={disconnect.isPending} onClick={() => setAsking(true)}>
            {disconnect.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            Disconnect
          </Button>
        ) : (
          <Button variant="primary" size="sm" onClick={onSignIn}>
            Connect
          </Button>
        )}
      </div>
      {account.connected && account.usage.map((window) => <Usage key={window.name} window={window} />)}
      {account.connected &&
        account.limited.map((limit) => (
          <p key={limit.model} className="text-xs text-amber-200">
            {limit.model} has reached its limit and works again {until(limit.until)}.
          </p>
        ))}
      <ErrorText error={disconnect.error} />
      {asking && (
        <ConfirmDialog
          title={`Disconnect ${account.label}?`}
          confirm="Disconnect"
          variant="danger"
          onConfirm={() => disconnect.mutate(account.name)}
          onClose={() => setAsking(false)}
        >
          This signs you out and deletes the stored login. Agents can&apos;t use {account.label}{" "}
          until you connect it again.
        </ConfirmDialog>
      )}
    </div>
  );
}

/** Every AI account that can be connected, and the way to connect it. */
export function AccountList() {
  const accounts = useAccounts();
  const refresh = useRefreshSetup();
  const [signingIn, setSigningIn] = useState<Account | null>(null);
  return (
    <>
      {accounts.isLoading && <p className="text-xs text-ink-faint">Loading accounts…</p>}
      <ErrorText error={accounts.error} />
      {accounts.data?.map((account) => (
        <AccountRow key={account.name} account={account} onSignIn={() => setSigningIn(account)} />
      ))}
      {signingIn && (
        <Suspense>
          <SignInWindow account={signingIn} onConnected={refresh} onClose={() => setSigningIn(null)} />
        </Suspense>
      )}
    </>
  );
}
