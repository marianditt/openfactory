import { GitBranch } from "lucide-react";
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
        description="What the factory works on, and its quality exceptions."
      />
      <Section icon={GitBranch} title="Repository">
        <RepositoryForm />
      </Section>
      {config?.repo_connected && config.repo_default && (
        <QualityExceptionsCard repo={config.repo_default} />
      )}
    </div>
  );
}
