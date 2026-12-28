"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Check,
  Clock,
  Copy,
  Cpu,
  Play,
  Sparkles,
} from "lucide-react";
import { MonoId } from "@/components/ui/MonoId";
import { SpanKindBadge } from "@/components/ui/SpanKindBadge";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { PayloadJsonViewer } from "@/components/traces/detail/PayloadJsonViewer";
import {
  formatCostUsd,
  formatSubMsDuration,
  formatTokens,
  formatUtcIso,
} from "@/lib/format";
import type { EventRecordItem, SpanRecordItem } from "@/lib/types";

export type InspectorTab = "io" | "error" | "metadata" | "events";

interface SpanInspectorPanelProps {
  traceId: string;
  traceStartMs: number;
  span: SpanRecordItem | null;
  spanEvents: EventRecordItem[];
  activeTab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  artifactCache: Record<string, unknown>;
  onCacheArtifact: (artifactId: string, content: unknown) => void;
}

export function SpanInspectorPanel({
  traceId,
  traceStartMs,
  span,
  spanEvents,
  activeTab,
  onTabChange,
  artifactCache,
  onCacheArtifact,
}: SpanInspectorPanelProps) {
  const [copiedStack, setCopiedStack] = useState(false);

  useEffect(() => {
    if (!copiedStack) return;
    const timer = window.setTimeout(() => setCopiedStack(false), 1800);
    return () => window.clearTimeout(timer);
  }, [copiedStack]);

  if (!span) {
    return (
      <div className="flex h-full items-center justify-center rounded-lg border border-[#243047] bg-[#161F30] p-6 text-xs text-[#94A3B8]">
        Select a span from the Execution Tree or Timeline Waterfall to inspect payloads and metadata.
      </div>
    );
  }

  const ioCount =
    (span.input !== null && span.input !== undefined ? 1 : 0) +
    (span.output !== null && span.output !== undefined ? 1 : 0);
  const hasError = span.error !== null || span.status === "error";
  const attrCount = Object.keys(span.attributes ?? {}).length;

  const modelLabel =
    span.provider && span.model
      ? `${span.provider} / ${span.model}`
      : span.model || span.provider || null;

  const stacktrace =
    span.error && typeof span.error.stacktrace === "string"
      ? span.error.stacktrace
      : null;

  async function handleCopyStack() {
    if (!stacktrace) return;
    try {
      await navigator.clipboard.writeText(stacktrace);
      setCopiedStack(true);
    } catch {
      setCopiedStack(false);
    }
  }

  const tabs: Array<{
    id: InspectorTab;
    label: string;
    count: number;
    isError?: boolean;
  }> = [
    { id: "io", label: "I/O", count: ioCount },
    { id: "error", label: "Error", count: hasError ? 1 : 0, isError: hasError },
    { id: "metadata", label: "Metadata", count: attrCount },
    { id: "events", label: "Events", count: spanEvents.length },
  ];

  const replayHref = `/replay?traceId=${encodeURIComponent(traceId)}&focusSpanId=${encodeURIComponent(span.span_id)}`;

  return (
    <aside
      data-testid="span-inspector-panel"
      aria-label="Span Inspector"
      className="flex h-full min-h-0 flex-col overflow-hidden rounded-lg border border-[#243047] bg-[#161F30]"
    >
      {/* Sticky Header */}
      <div className="shrink-0 space-y-2.5 border-b border-[#243047] bg-[#0B0F17]/80 p-3.5">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <SpanKindBadge kind={span.kind} />
              <StatusBadge status={span.status} />
            </div>
            <h3
              data-testid="inspector-span-name"
              className="truncate text-sm font-semibold text-[#F1F5F9]"
            >
              {span.name}
            </h3>
          </div>

          <Link
            href={replayHref}
            className="inline-flex shrink-0 items-center gap-1 rounded border border-[#00D9FF]/45 bg-[#00D9FF]/10 px-2.5 py-1 text-[11px] font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/20"
          >
            <Play className="h-3 w-3" aria-hidden="true" />
            <span>Replay from This Span</span>
          </Link>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 text-xs">
          <MonoId id={span.span_id} />
          <span className="font-mono-tabular inline-flex items-center gap-1 rounded border border-[#243047] bg-[#161F30] px-2 py-0.5 text-[11px] text-[#CBD5E1]">
            <Clock className="h-3 w-3 text-[#00D9FF]" aria-hidden="true" />
            <span>{formatSubMsDuration(span.duration_ms)}</span>
          </span>
          {modelLabel ? (
            <span className="font-mono-tabular inline-flex items-center gap-1 rounded border border-[#818CF8]/35 bg-[#818CF8]/10 px-2 py-0.5 text-[11px] text-[#A5B4FC]">
              <Sparkles className="h-3 w-3" aria-hidden="true" />
              <span>{modelLabel}</span>
            </span>
          ) : null}
        </div>
      </div>

      {/* Tab Strip */}
      <div
        role="tablist"
        aria-label="Span Inspector tabs"
        className="flex shrink-0 items-center gap-1 border-b border-[#243047] bg-[#0B0F17]/50 px-3 pt-2"
      >
        {tabs.map((tab) => {
          const active = tab.id === activeTab;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onTabChange(tab.id)}
              className={`inline-flex items-center gap-1.5 border-b-2 px-2.5 py-1.5 text-xs font-medium transition-colors ${
                active
                  ? "border-[#00D9FF] text-[#F1F5F9]"
                  : "border-transparent text-[#94A3B8] hover:text-[#CBD5E1]"
              }`}
            >
              <span>{tab.label}</span>
              <span
                className={`font-mono-tabular rounded px-1.5 py-0 text-[10px] ${
                  tab.isError
                    ? "bg-[#2A1218] text-[#EF4444]"
                    : active
                      ? "bg-[#1C273D] text-[#00D9FF]"
                      : "bg-[#161F30] text-[#64748B]"
                }`}
              >
                {tab.count}
              </span>
            </button>
          );
        })}
      </div>

      {/* Scrollable Tab Body */}
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3.5">
        {activeTab === "io" ? (
          <>
            <PayloadJsonViewer
              label="Input Payload"
              value={span.input}
              traceId={traceId}
              artifactCache={artifactCache}
              onCacheArtifact={onCacheArtifact}
            />
            <PayloadJsonViewer
              label="Output Payload"
              value={span.output}
              traceId={traceId}
              artifactCache={artifactCache}
              onCacheArtifact={onCacheArtifact}
            />
          </>
        ) : null}

        {activeTab === "error" ? (
          hasError ? (
            <div className="space-y-3">
              <div className="space-y-2 rounded-md border border-[#EF4444]/45 bg-[#2A1218] p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-xs font-semibold text-[#FCA5A5]">
                    <AlertTriangle className="h-4 w-4 text-[#EF4444]" aria-hidden="true" />
                    <span className="font-mono-tabular">
                      {span.error?.type ?? "ExecutionError"}
                    </span>
                  </div>
                  {typeof span.error?.retryable === "boolean" ? (
                    <span className="font-mono-tabular rounded border border-[#EF4444]/40 bg-[#0B0F17]/70 px-2 py-0.5 text-[10px] text-[#FCA5A5]">
                      {span.error.retryable ? "retryable: true" : "retryable: false"}
                    </span>
                  ) : null}
                </div>
                <p className="font-mono-tabular text-xs leading-relaxed text-[#F1F5F9]">
                  {span.error?.message ?? "Span ended with error status."}
                </p>
              </div>

              {stacktrace ? (
                <div className="rounded-md border border-[#243047] bg-[#0B0F17]">
                  <div className="flex items-center justify-between border-b border-[#243047]/80 px-3 py-1.5">
                    <span className="text-[11px] font-medium uppercase tracking-wider text-[#94A3B8]">
                      Stacktrace
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleCopyStack()}
                      className="inline-flex items-center gap-1 rounded border border-[#243047] bg-[#161F30] px-2 py-0.5 text-[11px] text-[#CBD5E1] hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
                    >
                      {copiedStack ? (
                        <>
                          <Check className="h-3 w-3 text-[#10B981]" aria-hidden="true" />
                          <span className="text-[#10B981]">Copied</span>
                        </>
                      ) : (
                        <>
                          <Copy className="h-3 w-3 text-[#64748B]" aria-hidden="true" />
                          <span>Copy Stacktrace</span>
                        </>
                      )}
                    </button>
                  </div>
                  <pre className="font-mono-tabular max-h-72 overflow-auto p-3 text-xs leading-relaxed text-[#FCA5A5]">
                    <code>{stacktrace}</code>
                  </pre>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="rounded-md border border-[#243047] bg-[#0B0F17] p-4 text-xs text-[#94A3B8]">
              No error recorded on this span.
            </div>
          )
        ) : null}

        {activeTab === "metadata" ? (
          <div className="space-y-3">
            {span.usage ? (
              <div className="space-y-2 rounded-md border border-[#243047] bg-[#0B0F17] p-3">
                <div className="flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-[#94A3B8]">
                  <Cpu className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
                  <span>Token Usage</span>
                </div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <div className="rounded border border-[#243047] bg-[#161F30] px-2.5 py-1.5">
                    <div className="text-[10px] text-[#64748B]">Input</div>
                    <div className="font-mono-tabular text-xs font-semibold text-[#F1F5F9]">
                      {formatTokens(span.usage.input_tokens)}
                    </div>
                  </div>
                  <div className="rounded border border-[#243047] bg-[#161F30] px-2.5 py-1.5">
                    <div className="text-[10px] text-[#64748B]">Output</div>
                    <div className="font-mono-tabular text-xs font-semibold text-[#F1F5F9]">
                      {formatTokens(span.usage.output_tokens)}
                    </div>
                  </div>
                  <div className="rounded border border-[#243047] bg-[#161F30] px-2.5 py-1.5">
                    <div className="text-[10px] text-[#64748B]">Total</div>
                    <div className="font-mono-tabular text-xs font-semibold text-[#F1F5F9]">
                      {formatTokens(span.usage.total_tokens)}
                    </div>
                  </div>
                  <div className="rounded border border-[#243047] bg-[#161F30] px-2.5 py-1.5">
                    <div className="text-[10px] text-[#64748B]">Est. Cost</div>
                    <div className="font-mono-tabular text-xs font-semibold text-[#F1F5F9]">
                      {formatCostUsd(span.usage.estimated_cost_usd)}
                    </div>
                  </div>
                </div>
              </div>
            ) : null}

            <div className="space-y-2 rounded-md border border-[#243047] bg-[#0B0F17] p-3 text-xs">
              <div className="text-[11px] font-medium uppercase tracking-wider text-[#94A3B8]">
                Replay Provenance
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-mono-tabular rounded border border-[#243047] bg-[#161F30] px-2 py-0.5 text-[#00D9FF]">
                  source:{" "}
                  {String(span.replay_provenance?.dependency_source ?? "recorded")}
                </span>
                {span.replay_provenance?.source_span_id ? (
                  <div className="flex items-center gap-1.5">
                    <span className="text-[#64748B]">Source Span:</span>
                    <MonoId id={String(span.replay_provenance.source_span_id)} />
                  </div>
                ) : null}
              </div>
            </div>

            <PayloadJsonViewer
              label="Span Attributes"
              value={span.attributes}
              traceId={traceId}
              artifactCache={artifactCache}
              onCacheArtifact={onCacheArtifact}
            />
          </div>
        ) : null}

        {activeTab === "events" ? (
          spanEvents.length === 0 ? (
            <div className="rounded-md border border-[#243047] bg-[#0B0F17] p-4 text-xs text-[#94A3B8]">
              No point-in-time events recorded for this span.
            </div>
          ) : (
            <div className="space-y-2.5">
              {spanEvents.map((evt) => {
                const evtMs = Date.parse(evt.timestamp);
                const relMs =
                  !Number.isNaN(evtMs) && traceStartMs > 0
                    ? Math.max(0, evtMs - traceStartMs)
                    : null;
                return (
                  <div
                    key={evt.event_id}
                    data-testid={`span-event-${evt.event_id}`}
                    className="space-y-2 rounded-md border border-[#243047] bg-[#0B0F17] p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="font-mono-tabular font-semibold text-[#00D9FF]">
                        {evt.event_type}
                      </span>
                      <span
                        title={formatUtcIso(evt.timestamp)}
                        className="font-mono-tabular text-[11px] text-[#94A3B8]"
                      >
                        {relMs !== null
                          ? `+${formatSubMsDuration(relMs)}`
                          : formatUtcIso(evt.timestamp)}
                      </span>
                    </div>
                    {evt.payload !== null && evt.payload !== undefined ? (
                      <PayloadJsonViewer
                        label="Event Payload"
                        value={evt.payload}
                        traceId={traceId}
                        artifactCache={artifactCache}
                        onCacheArtifact={onCacheArtifact}
                        defaultExpanded={false}
                      />
                    ) : null}
                  </div>
                );
              })}
            </div>
          )
        ) : null}
      </div>
    </aside>
  );
}
