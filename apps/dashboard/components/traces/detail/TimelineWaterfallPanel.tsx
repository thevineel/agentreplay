"use client";

import type { SpanKind } from "@agentreplay/contracts";
import { formatSubMsDuration } from "@/lib/format";
import type { FlatSpanRow } from "@/lib/trace-tree";

const BAR_COLORS: Record<SpanKind, string> = {
  agent: "bg-[#00D9FF]",
  llm: "bg-[#818CF8]",
  tool: "bg-[#F59E0B]",
  retriever: "bg-[#10B981]",
  embedding: "bg-[#38BDF8]",
  chain: "bg-[#94A3B8]",
};

interface TimelineWaterfallRulerProps {
  totalDurationMs: number;
}

export function TimelineWaterfallRuler({ totalDurationMs }: TimelineWaterfallRulerProps) {
  const ticks = [0, 0.25, 0.5, 0.75, 1];

  return (
    <div
      data-testid="timeline-ruler"
      className="relative flex h-full items-center bg-[#0B0F17]/95 px-3 py-2"
    >
      <div className="relative h-4 w-full">
        {ticks.map((fraction) => {
          const label = formatSubMsDuration(totalDurationMs * fraction);
          const leftPct = fraction * 100;
          const alignClass =
            fraction === 0
              ? "translate-x-0"
              : fraction === 1
                ? "-translate-x-full"
                : "-translate-x-1/2";
          return (
            <span
              key={fraction}
              style={{ left: `${leftPct}%` }}
              className={`font-mono-tabular absolute top-0 text-[10px] text-[#94A3B8] ${alignClass}`}
            >
              {label}
            </span>
          );
        })}
      </div>
    </div>
  );
}

interface TimelineWaterfallRowProps {
  row: FlatSpanRow;
  isSelected: boolean;
  onSelect: (spanId: string) => void;
}

export function TimelineWaterfallRow({
  row,
  isSelected,
  onSelect,
}: TimelineWaterfallRowProps) {
  const barColor = row.hasError ? "bg-[#EF4444]" : BAR_COLORS[row.span.kind];
  const tooltipLines = [
    `${row.span.name} (${row.span.kind})`,
    `Status: ${row.span.status}`,
    `Start: +${formatSubMsDuration(row.offsetMs)}`,
    `Duration: ${formatSubMsDuration(row.durationMs)}`,
    row.span.model
      ? `Model: ${row.span.provider ? `${row.span.provider}/` : ""}${row.span.model}`
      : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const placeDurationInside = row.widthPct >= 18;
  const labelLeftPct = Math.min(92, row.offsetPct + row.widthPct + 0.8);

  return (
    <div
      data-testid={`timeline-row-${row.spanId}`}
      data-selected={isSelected ? "true" : "false"}
      title={tooltipLines}
      onClick={() => onSelect(row.spanId)}
      className={`relative flex h-[36px] cursor-pointer items-center px-3 transition-colors ${
        isSelected
          ? "bg-[#1C273D]"
          : row.hasError
            ? "bg-[#EF4444]/[0.06] hover:bg-[#1C273D]/80"
            : "hover:bg-[#1C273D]/70"
      }`}
    >
      <div className="relative h-5 w-full">
        {/* Vertical ruler gridlines */}
        <span
          aria-hidden="true"
          style={{ left: "25%" }}
          className="pointer-events-none absolute inset-y-0 w-px bg-[#243047]/60"
        />
        <span
          aria-hidden="true"
          style={{ left: "50%" }}
          className="pointer-events-none absolute inset-y-0 w-px bg-[#243047]/60"
        />
        <span
          aria-hidden="true"
          style={{ left: "75%" }}
          className="pointer-events-none absolute inset-y-0 w-px bg-[#243047]/60"
        />

        {/* Duration bar */}
        <div
          data-testid={`timeline-bar-${row.spanId}`}
          style={{
            left: `${row.offsetPct}%`,
            width: `${row.widthPct}%`,
          }}
          className={`absolute top-1 flex h-3 items-center rounded-sm px-1 transition-opacity ${barColor} ${
            isSelected ? "ring-1 ring-[#00D9FF] ring-offset-1 ring-offset-[#161F30]" : "opacity-90"
          }`}
        >
          {placeDurationInside ? (
            <span className="font-mono-tabular truncate text-[10px] font-semibold text-[#0B0F17]">
              {formatSubMsDuration(row.durationMs)}
            </span>
          ) : null}
        </div>

        {!placeDurationInside ? (
          <span
            style={{ left: `${labelLeftPct}%` }}
            className={`font-mono-tabular pointer-events-none absolute top-0.5 text-[10px] whitespace-nowrap ${
              row.hasError ? "text-[#FCA5A5]" : "text-[#CBD5E1]"
            }`}
          >
            {formatSubMsDuration(row.durationMs)}
          </span>
        ) : null}
      </div>
    </div>
  );
}
