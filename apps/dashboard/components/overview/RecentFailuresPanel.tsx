import Link from "next/link";
import { ArrowUpRight, CheckCircle2, Play, XOctagon } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { MonoId } from "@/components/ui/MonoId";
import { StatusBadge } from "@/components/ui/StatusBadge";
import {
  formatExactDurationMs,
  formatRelativeTimestamp,
  formatUtcIso,
} from "@/lib/format";
import type { RecentFailureItem, SummaryWindow } from "@/lib/types";

interface RecentFailuresPanelProps {
  failures: RecentFailureItem[];
  window: SummaryWindow;
}

export function RecentFailuresPanel({ failures, window }: RecentFailuresPanelProps) {
  if (failures.length === 0) {
    return (
      <EmptyState
        icon={<CheckCircle2 className="h-5 w-5 text-[#10B981]" aria-hidden="true" />}
        title={`No failed traces in the last ${window}`}
        description="All recorded agent runs within this lookback window completed without uncaught tool or LLM errors."
        action={
          <Link
            href="/traces"
            className="inline-flex items-center gap-1.5 rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-1.5 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
          >
            <span>Open Trace Explorer</span>
            <ArrowUpRight className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
          </Link>
        }
      />
    );
  }

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between gap-4">
        <div>
          <CardTitle className="flex items-center gap-2">
            <XOctagon className="h-4 w-4 text-[#EF4444]" aria-hidden="true" />
            <span>Recent Failed Traces</span>
          </CardTitle>
          <CardDescription>
            Latest {failures.length} failed execution{failures.length === 1 ? "" : "s"} in the last{" "}
            {window}. Inspect timeline or reproduce offline in Replay Studio.
          </CardDescription>
        </div>
        <Link
          href="/traces?status=error"
          className="inline-flex items-center gap-1 rounded border border-[#243047] bg-[#0B0F17] px-2.5 py-1 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
        >
          <span>View all errors</span>
          <ArrowUpRight className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
        </Link>
      </CardHeader>
      <CardContent className="p-0">
        <div className="divide-y divide-[#243047]">
          {failures.map((item) => (
            <div
              key={item.trace_id}
              data-testid="recent-failure-row"
              className="flex flex-col gap-3 px-4 py-3 transition-colors hover:bg-[#1C273D]/70 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge status="error" />
                  <Link
                    href={`/traces/${item.trace_id}`}
                    className="truncate text-sm font-medium text-[#F1F5F9] hover:text-[#00D9FF]"
                  >
                    {item.root_name ?? "unnamed_trace"}
                  </Link>
                  <MonoId id={item.trace_id} />
                </div>
                <p className="font-mono-tabular truncate text-xs text-[#FCA5A5]">
                  {item.error_type ? `${item.error_type}: ` : ""}
                  {item.error_message || "Execution failed without error message"}
                </p>
              </div>

              <div className="flex shrink-0 flex-wrap items-center gap-3">
                <span className="font-mono-tabular text-xs text-[#CBD5E1]">
                  {formatExactDurationMs(item.duration_ms)}
                </span>
                <span
                  title={formatUtcIso(item.started_at)}
                  className="font-mono-tabular text-xs text-[#94A3B8]"
                >
                  {formatRelativeTimestamp(item.started_at)}
                </span>
                <div className="flex items-center gap-1.5">
                  <Link
                    href={`/traces/${item.trace_id}`}
                    className="inline-flex items-center gap-1 rounded border border-[#243047] bg-[#0B0F17] px-2.5 py-1 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
                  >
                    <span>Inspect</span>
                    <ArrowUpRight className="h-3 w-3 text-[#00D9FF]" aria-hidden="true" />
                  </Link>
                  <Link
                    href={`/replay?traceId=${encodeURIComponent(item.trace_id)}`}
                    className="inline-flex items-center gap-1 rounded border border-[#00D9FF]/40 bg-[#00D9FF]/10 px-2.5 py-1 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/20"
                  >
                    <Play className="h-3 w-3" aria-hidden="true" />
                    <span>Reproduce</span>
                  </Link>
                </div>
              </div>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}
