"use client";

import { useRouter } from "next/navigation";
import { MonoId } from "@/components/ui/MonoId";
import { StatusBadge } from "@/components/ui/StatusBadge";
import {
  formatExactDurationMs,
  formatRelativeTimestamp,
  formatTokens,
  formatUtcIso,
} from "@/lib/format";
import type { TraceSummaryItem } from "@/lib/types";

interface TraceTableProps {
  traces: TraceSummaryItem[];
  selectedIndex: number;
  onSelectIndex: (index: number) => void;
}

export function TraceTable({ traces, selectedIndex, onSelectIndex }: TraceTableProps) {
  const router = useRouter();

  return (
    <div className="overflow-x-auto rounded-lg border border-[#243047] bg-[#161F30]">
      <table className="w-full border-collapse text-left text-xs">
        <thead>
          <tr className="border-b border-[#243047] bg-[#0B0F17]/70 text-[11px] font-medium uppercase tracking-wider text-[#64748B]">
            <th className="px-3.5 py-2.5">Status</th>
            <th className="px-3.5 py-2.5">Trace Name</th>
            <th className="px-3.5 py-2.5">Trace ID</th>
            <th className="px-3.5 py-2.5">Model / Spans</th>
            <th className="px-3.5 py-2.5 text-right">Duration</th>
            <th className="px-3.5 py-2.5 text-right">Tokens</th>
            <th className="px-3.5 py-2.5 text-right">Started</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[#243047]/80">
          {traces.map((trace, idx) => {
            const isSelected = idx === selectedIndex;
            const isFailed = trace.status === "error";
            const modelLabel =
              trace.models && trace.models.length > 0 ? trace.models.join(", ") : "—";

            return (
              <tr
                key={trace.trace_id}
                data-testid="trace-row"
                data-selected={isSelected ? "true" : "false"}
                aria-selected={isSelected}
                onMouseEnter={() => onSelectIndex(idx)}
                onClick={() => router.push(`/traces/${trace.trace_id}`)}
                className={`cursor-pointer border-l-2 transition-colors ${
                  isSelected
                    ? "border-l-[#00D9FF] bg-[#1C273D]"
                    : isFailed
                      ? "border-l-[#EF4444]/60 bg-[#EF4444]/[0.04] hover:bg-[#1C273D]/80"
                      : "border-l-transparent hover:bg-[#1C273D]/70"
                }`}
              >
                <td className="whitespace-nowrap px-3.5 py-2.5 align-top">
                  <StatusBadge status={trace.status} />
                </td>

                <td className="max-w-xs px-3.5 py-2.5 align-top">
                  <div className="truncate font-medium text-[#F1F5F9]">
                    {trace.root_name ?? "unnamed_trace"}
                  </div>
                  {isFailed && trace.error_preview ? (
                    <div
                      title={`${trace.error_preview.type}: ${trace.error_preview.message}`}
                      className="font-mono-tabular mt-0.5 truncate text-[11px] text-[#FCA5A5]"
                    >
                      {trace.error_preview.type}: {trace.error_preview.message}
                    </div>
                  ) : null}
                </td>

                <td className="whitespace-nowrap px-3.5 py-2.5 align-top">
                  <MonoId id={trace.trace_id} />
                </td>

                <td className="whitespace-nowrap px-3.5 py-2.5 align-top">
                  <div className="font-mono-tabular text-xs text-[#CBD5E1]">{modelLabel}</div>
                  <div className="font-mono-tabular text-[11px] text-[#64748B]">
                    {trace.span_count} {trace.span_count === 1 ? "span" : "spans"}
                    {trace.error_count > 0 ? (
                      <span className="text-[#EF4444]"> · {trace.error_count} err</span>
                    ) : null}
                  </div>
                </td>

                <td className="font-mono-tabular whitespace-nowrap px-3.5 py-2.5 text-right align-top text-[#F1F5F9]">
                  {formatExactDurationMs(trace.duration_ms)}
                </td>

                <td className="font-mono-tabular whitespace-nowrap px-3.5 py-2.5 text-right align-top text-[#CBD5E1]">
                  {formatTokens(trace.total_tokens)}
                </td>

                <td
                  title={formatUtcIso(trace.started_at)}
                  className="font-mono-tabular whitespace-nowrap px-3.5 py-2.5 text-right align-top text-[#94A3B8]"
                >
                  {formatRelativeTimestamp(trace.started_at)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
