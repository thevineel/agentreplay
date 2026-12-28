import { Activity } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";

export default function TracesPage() {
  return (
    <PlaceholderView
      title="Traces"
      description="Cursor-paginated trace history, latency breakdown, and filterable execution timeline coming in Task 4.2."
      badge="TASK 4.2"
      icon={<Activity className="h-5 w-5" aria-hidden="true" />}
      codeHint="GET /api/agentreplay/api/v1/traces?limit=25"
      ctaHref="/settings"
      ctaLabel="Configure API Key"
    />
  );
}
