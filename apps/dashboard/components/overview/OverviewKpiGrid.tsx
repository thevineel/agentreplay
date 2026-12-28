import { Activity, AlertTriangle, Clock, Cpu } from "lucide-react";
import { Card, CardContent } from "@/components/ui/Card";
import {
  formatCostUsd,
  formatExactDurationMs,
  formatPercent,
  formatTokens,
} from "@/lib/format";
import type { TraceOverviewSummary } from "@/lib/types";

interface OverviewKpiGridProps {
  summary: TraceOverviewSummary;
}

export function OverviewKpiGrid({ summary }: OverviewKpiGridProps) {
  const hasErrors = summary.error_rate > 0 || summary.error_traces > 0;
  const okTraces = Math.max(0, summary.total_traces - summary.error_traces);

  return (
    <div
      data-testid="overview-kpi-grid"
      className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4"
    >
      <Card>
        <CardContent className="space-y-2.5">
          <div className="flex items-center justify-between text-xs font-medium text-[#94A3B8]">
            <span>Trace Volume</span>
            <Activity className="h-4 w-4 text-[#00D9FF]" aria-hidden="true" />
          </div>
          <div
            data-testid="kpi-trace-volume"
            className="font-mono-tabular text-2xl font-semibold tracking-tight text-[#F1F5F9]"
          >
            {summary.total_traces.toLocaleString()}
          </div>
          <div className="font-mono-tabular flex items-center gap-3 text-[11px] text-[#94A3B8]">
            <span className="text-[#10B981]">{okTraces.toLocaleString()} ok</span>
            <span className={summary.error_traces > 0 ? "text-[#EF4444]" : "text-[#64748B]"}>
              {summary.error_traces.toLocaleString()} err
            </span>
          </div>
        </CardContent>
      </Card>

      <Card variant={hasErrors ? "error" : "default"}>
        <CardContent className="space-y-2.5">
          <div className="flex items-center justify-between text-xs font-medium text-[#94A3B8]">
            <span>Error Rate</span>
            <AlertTriangle
              className={`h-4 w-4 ${hasErrors ? "text-[#EF4444]" : "text-[#10B981]"}`}
              aria-hidden="true"
            />
          </div>
          <div
            data-testid="kpi-error-rate"
            className={`font-mono-tabular text-2xl font-semibold tracking-tight ${
              hasErrors ? "text-[#EF4444]" : "text-[#10B981]"
            }`}
          >
            {formatPercent(summary.error_rate)}
          </div>
          <div className="font-mono-tabular text-[11px] text-[#94A3B8]">
            {hasErrors
              ? `${summary.error_traces.toLocaleString()} failed in ${summary.window}`
              : `Zero failures in ${summary.window}`}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-2.5">
          <div className="flex items-center justify-between text-xs font-medium text-[#94A3B8]">
            <span>Latency (p50 / p95)</span>
            <Clock className="h-4 w-4 text-[#00D9FF]" aria-hidden="true" />
          </div>
          <div
            data-testid="kpi-latency"
            className="font-mono-tabular text-2xl font-semibold tracking-tight text-[#F1F5F9]"
          >
            {formatExactDurationMs(summary.p50_duration_ms)}
          </div>
          <div className="font-mono-tabular flex items-center justify-between text-[11px] text-[#94A3B8]">
            <span>p95: {formatExactDurationMs(summary.p95_duration_ms)}</span>
            <span className="text-[#64748B]">end-to-end</span>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-2.5">
          <div className="flex items-center justify-between text-xs font-medium text-[#94A3B8]">
            <span>Token Usage &amp; Est. Cost</span>
            <Cpu className="h-4 w-4 text-[#00D9FF]" aria-hidden="true" />
          </div>
          <div
            data-testid="kpi-tokens"
            className="font-mono-tabular text-2xl font-semibold tracking-tight text-[#F1F5F9]"
          >
            {formatTokens(summary.total_tokens)}
          </div>
          <div className="font-mono-tabular flex items-center justify-between text-[11px] text-[#94A3B8]">
            <span>Est. {formatCostUsd(summary.estimated_cost_usd)}</span>
            <span className="text-[#64748B]">total tokens</span>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
