"use client";

import Link from "next/link";
import { ArrowLeft, Bug, Download, Play, ShieldCheck } from "lucide-react";
import { MonoId } from "@/components/ui/MonoId";
import { StatusBadge } from "@/components/ui/StatusBadge";
import {
  formatCostUsd,
  formatExactDurationMs,
  formatRelativeTimestamp,
  formatTokens,
  formatUtcIso,
} from "@/lib/format";
import type { TraceSummaryItem } from "@/lib/types";

interface TraceDetailHeaderProps {
  trace: TraceSummaryItem;
  resolvedRootName: string | null;
  errorCount: number;
  exporting?: boolean;
  onJumpToFirstError: () => void;
  onExportJson: () => void;
}

export function TraceDetailHeader({
  trace,
  resolvedRootName,
  errorCount,
  exporting = false,
  onJumpToFirstError,
  onExportJson,
}: TraceDetailHeaderProps) {
  const displayName = trace.root_name ?? resolvedRootName ?? "unnamed_trace";
  const redactedFields =
    typeof trace.redaction_summary?.fields_redacted === "number"
      ? trace.redaction_summary.fields_redacted
      : 0;
  const isRedacted = Boolean(trace.redaction_summary?.redacted) || redactedFields > 0;

  return (
    <div className="space-y-3 rounded-lg border border-[#243047] bg-[#161F30] p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <Link
            href="/traces"
            className="inline-flex items-center gap-1 rounded border border-[#243047] bg-[#0B0F17] px-2 py-1 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
          >
            <ArrowLeft className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
            <span>Traces</span>
          </Link>

          <StatusBadge status={trace.status} />

          <h2 className="truncate text-base font-semibold tracking-tight text-[#F1F5F9]">
            {displayName}
          </h2>

          {isRedacted ? (
            <span
              data-testid="redaction-pill"
              className="font-mono-tabular inline-flex items-center gap-1 rounded border border-[#10B981]/35 bg-[#10B981]/10 px-2 py-0.5 text-[11px] text-[#10B981]"
            >
              <ShieldCheck className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span>
                {redactedFields > 0
                  ? `Redacted (${redactedFields})`
                  : "SDK Redacted"}
              </span>
            </span>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {errorCount > 0 ? (
            <button
              type="button"
              onClick={onJumpToFirstError}
              className="inline-flex items-center gap-1.5 rounded-md border border-[#EF4444]/45 bg-[#2A1218] px-3 py-1.5 text-xs font-medium text-[#FCA5A5] transition-colors hover:bg-[#EF4444]/20"
            >
              <Bug className="h-3.5 w-3.5 text-[#EF4444]" aria-hidden="true" />
              <span>Jump to First Error</span>
            </button>
          ) : null}

          <button
            type="button"
            onClick={onExportJson}
            disabled={exporting}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-1.5 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9] disabled:cursor-not-allowed disabled:opacity-60"
          >
            <Download className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
            <span>{exporting ? "Exporting..." : "Export Replay Artifact"}</span>
          </button>

          <Link
            href={`/replay?traceId=${encodeURIComponent(trace.trace_id)}`}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#00D9FF]/45 bg-[#00D9FF]/15 px-3 py-1.5 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/25"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Open in Replay Studio</span>
          </Link>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-[#243047]/80 pt-3 text-xs">
        <div className="flex items-center gap-1.5">
          <span className="text-[#64748B]">Trace</span>
          <MonoId id={trace.trace_id} />
        </div>

        {trace.session_id ? (
          <div className="flex items-center gap-1.5">
            <span className="text-[#64748B]">Session</span>
            <MonoId id={trace.session_id} />
          </div>
        ) : null}

        <div className="font-mono-tabular flex items-center gap-1.5 text-[#CBD5E1]">
          <span className="text-[#64748B]">Duration:</span>
          <span className="text-[#F1F5F9]">{formatExactDurationMs(trace.duration_ms)}</span>
        </div>

        <div className="font-mono-tabular flex items-center gap-1.5 text-[#CBD5E1]">
          <span className="text-[#64748B]">Tokens:</span>
          <span className="text-[#F1F5F9]">{formatTokens(trace.total_tokens)}</span>
        </div>

        <div className="font-mono-tabular flex items-center gap-1.5 text-[#CBD5E1]">
          <span className="text-[#64748B]">Est. Cost:</span>
          <span className="text-[#F1F5F9]">{formatCostUsd(trace.estimated_cost_usd)}</span>
        </div>

        <div className="font-mono-tabular flex items-center gap-1.5 text-[#CBD5E1]">
          <span className="text-[#64748B]">Spans:</span>
          <span className="text-[#F1F5F9]">{trace.span_count}</span>
          {trace.error_count > 0 ? (
            <span className="text-[#EF4444]">({trace.error_count} err)</span>
          ) : null}
        </div>

        <div
          title={formatUtcIso(trace.started_at)}
          className="font-mono-tabular ml-auto text-[#94A3B8]"
        >
          Started {formatRelativeTimestamp(trace.started_at)}
        </div>
      </div>
    </div>
  );
}
