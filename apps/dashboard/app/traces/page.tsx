import { Suspense } from "react";
import { TraceExplorer } from "@/components/traces/TraceExplorer";
import { Skeleton } from "@/components/ui/Skeleton";

function TracePageFallback() {
  return (
    <div className="mx-auto max-w-6xl space-y-4">
      <Skeleton className="h-10 w-64" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-80 w-full" />
    </div>
  );
}

export default function TracesPage() {
  return (
    <Suspense fallback={<TracePageFallback />}>
      <TraceExplorer />
    </Suspense>
  );
}
