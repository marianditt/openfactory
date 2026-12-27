import { Link } from "react-router-dom";
import { Bot, PlugZap } from "lucide-react";
import { AccountList } from "../components/setup/AccountList";
import { PageHeader, Section } from "../components/ui/section";

export default function AccountsPage() {
  return (
    <div className="page-shell space-y-3">
      <PageHeader icon={PlugZap} title="AI accounts" description="The accounts your agents work with." />
      <Section icon={PlugZap} title="Accounts">
        <AccountList />
        <p className="text-xs leading-relaxed text-ink-faint">
          Connect more than one, and agents continue with the next when one reaches its limit.
        </p>
      </Section>
      <Link
        to="/settings/agents"
        className="surface flex items-center gap-3 px-4 py-3 text-[13px] text-ink-muted transition hover:text-ink"
      >
        <Bot className="h-4 w-4 text-glow-soft" /> Choose how good and how economical the agents work
      </Link>
    </div>
  );
}
