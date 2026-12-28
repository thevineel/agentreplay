import { Activity } from "lucide-react";
import { PlaceholderView } from "@/components/layout/PlaceholderView";
import { MonoId } from "@/components/ui/MonoId";
import { Card, CardContent } from "@/components/ui/Card";

interface TraceDetailPageProps {
  params: Promise<{ traceId: string }>;
}

export default async function TraceDetailPage({ params }: TraceDetailPageProps) {
  const { traceId } = await params;

  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-4 py-3">
          <div className="flex items-center gap-3">
            <span className="text-xs font-medium text-[#94A3B8]">Target Trace ID</span>
            <MonoId id={traceId} />
          </div>
          <span className="font-mono-tabular text-[11px] text-[#64748B]">
            Ready for Task 4.2 waterfall &amp; span payload inspector
          </span>
        </CardContent>
      </Card>
      <PlaceholderView
        title="Trace Inspector"
        description="Waterfall span tree, MinIO artifact previews, and replay launch controls for this trace will land in Task 4.2."
        badge="TASK 4.2"
        icon={<Activity className="h-5 w-5" aria-hidden="true" />}
        codeHint={`GET /api/agentreplay/api/v1/traces/${traceId}/spans`}
        ctaHref="/traces"
        ctaLabel="Back to Traces"
      />
    </div>
  );
}
