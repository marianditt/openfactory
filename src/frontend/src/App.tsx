import { Link, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { PlugZap } from "lucide-react";
import { MobileNav, SideNav } from "./components/AppNav";
import { TopBar } from "./components/TopBar";
import { useConfig, useInbox } from "./hooks/useRuns";
import AgentsPage from "./pages/AgentsPage";
import ConnectorsPage from "./pages/ConnectorsPage";
import InboxPage from "./pages/InboxPage";
import RunPage from "./pages/RunPage";
import RunsPage from "./pages/RunsPage";
import SettingsPage from "./pages/SettingsPage";

function ActivationBanner() {
  return (
    <div className="border-b border-amber-400/25 bg-amber-400/[0.07] px-4 py-2 text-[11px] text-amber-100/90">
      <div className="mx-auto flex max-w-5xl items-center gap-2">
        <PlugZap className="h-3.5 w-3.5 shrink-0 text-amber-300" />
        <span className="min-w-0 flex-1">
          The factory is not activated yet. Connect a repository and an agent runtime to enable
          runs and model changes.
        </span>
        <Link
          to="/settings/connectors"
          className="shrink-0 rounded-md border border-amber-400/40 px-2 py-0.5 font-medium text-amber-200 transition hover:bg-amber-400/15"
        >
          Open connectors
        </Link>
      </div>
    </div>
  );
}

export default function App() {
  const config = useConfig();
  const inbox = useInbox();
  const location = useLocation();
  const pending = inbox.data?.length ?? 0;
  const showBanner = Boolean(
    config.data &&
      !config.data.ready &&
      !location.pathname.startsWith("/settings/connectors"),
  );

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar config={config.data} />
      {showBanner && <ActivationBanner />}

      <div className="flex flex-1">
        <SideNav pending={pending} />
        <main className="min-w-0 flex-1 pb-24 lg:pb-6">
          <Routes>
            <Route path="/" element={<RunsPage />} />
            <Route path="/runs/:runId" element={<RunPage />} />
            <Route path="/inbox" element={<InboxPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/settings/connectors" element={<ConnectorsPage />} />
            <Route path="/settings/agents" element={<AgentsPage />} />
            <Route path="/setup" element={<Navigate to="/settings/connectors" replace />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>

      <MobileNav pending={pending} />
    </div>
  );
}
