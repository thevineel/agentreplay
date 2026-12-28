import { TraceDetailWorkbench } from "@/components/traces/detail/TraceDetailWorkbench";

interface TraceDetailPageProps {
  params: Promise<{ traceId: string }>;
}

export default async function TraceDetailPage({ params }: TraceDetailPageProps) {
  const { traceId } = await params;

  return <TraceDetailWorkbench traceId={traceId} />;
}
