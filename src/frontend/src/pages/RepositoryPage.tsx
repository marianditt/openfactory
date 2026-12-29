import { GitBranch } from "lucide-react";
import { ChecksCard } from "../components/setup/ChecksCard";
import { QualityExceptionsCard } from "../components/setup/QualityExceptionsCard";
import { RepositoryForm } from "../components/setup/RepositoryForm";
import { PageHeader, Section } from "../components/ui/section";
import { useConfig } from "../hooks/useRuns";

export default function RepositoryPage() {
  const config = useConfig().data;
  return (
    <div className="page-shell space-y-3">
      <PageHeader
        icon={GitBranch}
        title="Repository"
        description="What the factory works on, and the checks a change must pass."
      />
      <Section icon={GitBranch} title="Repository">
        <RepositoryForm />
      </Section>
      {config?.repo_connected && <ChecksCard repo={config.repo_default} />}
      {config?.repo_connected && config.repo_default && (
        <QualityExceptionsCard repo={config.repo_default} />
      )}
    </div>
  );
}
