import { Navigate, Route, Routes } from "react-router-dom";
import { MobileNav, SideNav } from "./components/AppNav";
import { TopBar } from "./components/TopBar";
import { useConfig, useInbox } from "./hooks/useRuns";
import InboxPage from "./pages/InboxPage";
import RunPage from "./pages/RunPage";
import RunsPage from "./pages/RunsPage";
import SettingsPage from "./pages/SettingsPage";

export default function App() {
  const config = useConfig();
  const inbox = useInbox();
  const pending = inbox.data?.length ?? 0;

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar config={config.data} pending={pending} />

      <div className="flex flex-1">
        <SideNav pending={pending} />
        <main className="min-w-0 flex-1 pb-24 lg:pb-6">
          <Routes>
            <Route path="/" element={<RunsPage />} />
            <Route path="/runs/:runId" element={<RunPage />} />
            <Route path="/inbox" element={<InboxPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>

      <MobileNav pending={pending} />
    </div>
  );
}
