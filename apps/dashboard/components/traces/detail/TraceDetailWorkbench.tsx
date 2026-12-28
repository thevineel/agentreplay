"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { AlertCircle, ArrowLeft, SearchX } from "lucide-react";
import { Card, CardContent } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { Skeleton } from "@/components/ui/Skeleton";
import { TraceDetailHeader } from "@/components/traces/TraceDetailHeader";
import {
  ExecutionTreeHeader,
  ExecutionTreeRow,
} from "@/components/traces/detail/ExecutionTreePanel";
import {
  SpanInspectorPanel,
  type InspectorTab,
} from "@/components/traces/detail/SpanInspectorPanel";
import {
  TimelineWaterfallRow,
  TimelineWaterfallRuler,
} from "@/components/traces/detail/TimelineWaterfallPanel";
import { AgentReplayAPIError, apiClient } from "@/lib/api";
import {
  TRACE_ROW_HEIGHT,
  buildTraceTree,
  collectCollapsibleParentIds,
  computeVirtualWindow,
  findNextErrorSpanId,
  projectVisibleRows,
} from "@/lib/trace-tree";
import type {
  EventRecordItem,
  SpanRecordItem,
  TraceSummaryItem,
} from "@/lib/types";

interface TraceDetailWorkbenchProps {
  traceId: string;
}

function WorkbenchSkeleton() {
  return (
    <div data-testid="trace-detail-skeleton" className="space-y-4">
      <Skeleton className="h-24 w-full" />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <Skeleton className="h-[520px] lg:col-span-7" />
        <Skeleton className="h-[520px] lg:col-span-5" />
      </div>
    </div>
  );
}

export function TraceDetailWorkbench({ traceId }: TraceDetailWorkbenchProps) {
  const [trace, setTrace] = useState<TraceSummaryItem | null>(null);
  const [spans, setSpans] = useState<SpanRecordItem[]>([]);
  const [events, setEvents] = useState<EventRecordItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    isNotFound: boolean;
    isAuth: boolean;
  } | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  const [collapsedSpanIds, setCollapsedSpanIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<InspectorTab>("io");
  const [artifactCache, setArtifactCache] = useState<Record<string, unknown>>({});

  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(560);

  useEffect(() => {
    let active = true;
    async function load() {
      setLoading(true);
      setError(null);
      setExportError(null);
      try {
        const [traceRes, spansRes, eventsRes] = await Promise.all([
          apiClient.getTrace(traceId),
          apiClient.getTraceSpans(traceId),
          apiClient.getTraceEvents(traceId),
        ]);
        if (!active) return;

        setTrace(traceRes);
        setSpans(spansRes.items);
        setEvents(eventsRes.items);
        setCollapsedSpanIds(new Set());
        setArtifactCache({});

        const initialTree = buildTraceTree(
          spansRes.items,
          traceRes.started_at,
          traceRes.ended_at,
        );
        const initialId = initialTree.defaultSelectedSpanId;
        setSelectedSpanId(initialId);
        const initialSpan = initialId
          ? initialTree.nodesById[initialId]?.span
          : undefined;
        setActiveTab(
          initialSpan && (initialSpan.error !== null || initialSpan.status === "error")
            ? "error"
            : "io",
        );
      } catch (err) {
        if (!active) return;
        const isNotFound = err instanceof AgentReplayAPIError && err.status === 404;
        const isAuth =
          err instanceof AgentReplayAPIError &&
          (err.status === 401 || err.status === 403);
        setTrace(null);
        setError({
          message:
            err instanceof Error
              ? err.message
              : "Failed to load trace execution details.",
          isNotFound,
          isAuth,
        });
      } finally {
        if (active) {
          setLoading(false);
        }
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [traceId, reloadNonce]);

  const tree = useMemo(
    () => buildTraceTree(spans, trace?.started_at, trace?.ended_at),
    [spans, trace?.ended_at, trace?.started_at],
  );

  const visibleRows = useMemo(
    () => projectVisibleRows(tree, collapsedSpanIds),
    [collapsedSpanIds, tree],
  );

  const virtualWindow = useMemo(
    () =>
      computeVirtualWindow(
        visibleRows.length,
        scrollTop,
        viewportHeight,
        TRACE_ROW_HEIGHT,
      ),
    [scrollTop, viewportHeight, visibleRows.length],
  );

  const renderedRows = useMemo(
    () => visibleRows.slice(virtualWindow.startIndex, virtualWindow.endIndex),
    [virtualWindow.endIndex, virtualWindow.startIndex, visibleRows],
  );

  const hasCollapsibleParents = useMemo(
    () => collectCollapsibleParentIds(tree).size > 0,
    [tree],
  );

  const eventsBySpanId = useMemo(() => {
    const grouped: Record<string, EventRecordItem[]> = {};
    for (const evt of events) {
      const bucket = grouped[evt.span_id];
      if (bucket) {
        bucket.push(evt);
      } else {
        grouped[evt.span_id] = [evt];
      }
    }
    return grouped;
  }, [events]);

  // Measure synchronized scroll viewport height cleanly on mount & resize.
  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el) return;

    function measure() {
      if (el && el.clientHeight > 0) {
        setViewportHeight(el.clientHeight);
      }
    }
    measure();

    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(measure);
      ro.observe(el);
      return () => ro.disconnect();
    }
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [loading, trace]);

  const ensureRowInView = useCallback(
    (rowIndex: number) => {
      const el = scrollContainerRef.current;
      if (!el || rowIndex < 0) return;
      const rowTop = rowIndex * TRACE_ROW_HEIGHT;
      const rowBottom = rowTop + TRACE_ROW_HEIGHT;
      if (rowTop < el.scrollTop) {
        el.scrollTop = rowTop;
        setScrollTop(rowTop);
      } else if (rowBottom > el.scrollTop + Math.max(el.clientHeight, viewportHeight)) {
        const nextTop = Math.max(
          0,
          rowBottom - Math.max(el.clientHeight, viewportHeight),
        );
        el.scrollTop = nextTop;
        setScrollTop(nextTop);
      }
    },
    [viewportHeight],
  );

  const selectSpan = useCallback(
    (spanId: string, opts: { preferErrorTab?: boolean } = {}) => {
      setSelectedSpanId(spanId);
      const node = tree.nodesById[spanId];
      if (
        opts.preferErrorTab &&
        node &&
        (node.span.error !== null || node.span.status === "error")
      ) {
        setActiveTab("error");
      }
    },
    [tree.nodesById],
  );

  const handleToggleCollapse = useCallback((spanId: string) => {
    setCollapsedSpanIds((prev) => {
      const next = new Set(prev);
      if (next.has(spanId)) {
        next.delete(spanId);
      } else {
        next.add(spanId);
      }
      return next;
    });
  }, []);

  const handleJumpToSpan = useCallback(
    (targetSpanId: string, preferErrorTab = true) => {
      const ancestors = tree.ancestorIdsBySpanId[targetSpanId] ?? [];
      if (ancestors.length > 0) {
        setCollapsedSpanIds((prev) => {
          const next = new Set(prev);
          for (const ancestorId of ancestors) {
            next.delete(ancestorId);
          }
          return next;
        });
      }
      selectSpan(targetSpanId, { preferErrorTab });
      const expandedRows = projectVisibleRows(tree, new Set());
      const approxIdx = expandedRows.findIndex((r) => r.spanId === targetSpanId);
      if (approxIdx >= 0) {
        ensureRowInView(approxIdx);
      }
    },
    [ensureRowInView, selectSpan, tree],
  );

  const handleJumpToFirstError = useCallback(() => {
    const firstErr = tree.errorSpanIds[0];
    if (firstErr) {
      handleJumpToSpan(firstErr, true);
    }
  }, [handleJumpToSpan, tree.errorSpanIds]);

  const handleExportJson = useCallback(async () => {
    if (!trace || exporting) return;
    setExporting(true);
    setExportError(null);
    try {
      const bundle = await apiClient.downloadReplayBundle(trace.trace_id);
      const blob = new Blob([bundle.content], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = bundle.filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(
        err instanceof Error
          ? err.message
          : "Failed to export sanitized replay artifact.",
      );
    } finally {
      setExporting(false);
    }
  }, [exporting, trace]);

  const handleCacheArtifact = useCallback((artifactId: string, content: unknown) => {
    setArtifactCache((prev) => ({ ...prev, [artifactId]: content }));
  }, []);

  // Keyboard navigation across tree & waterfall rows.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.metaKey || e.ctrlKey || e.altKey) {
        return;
      }
      const target = e.target as HTMLElement | null;
      const tagName =
        typeof target?.tagName === "string" ? target.tagName.toLowerCase() : "";
      if (
        tagName === "input" ||
        tagName === "textarea" ||
        tagName === "select" ||
        Boolean(target?.isContentEditable)
      ) {
        return;
      }
      if (visibleRows.length === 0) {
        return;
      }

      const currentIdx = selectedSpanId
        ? visibleRows.findIndex((r) => r.spanId === selectedSpanId)
        : -1;

      if (e.key === "j" || e.key === "ArrowDown") {
        e.preventDefault();
        const nextIdx = currentIdx < visibleRows.length - 1 ? currentIdx + 1 : 0;
        const nextRow = visibleRows[nextIdx];
        if (nextRow) {
          selectSpan(nextRow.spanId);
          ensureRowInView(nextIdx);
        }
        return;
      }

      if (e.key === "k" || e.key === "ArrowUp") {
        e.preventDefault();
        const prevIdx =
          currentIdx > 0 ? currentIdx - 1 : Math.max(0, visibleRows.length - 1);
        const prevRow = visibleRows[prevIdx];
        if (prevRow) {
          selectSpan(prevRow.spanId);
          ensureRowInView(prevIdx);
        }
        return;
      }

      if (e.key === "ArrowRight" && currentIdx >= 0) {
        const row = visibleRows[currentIdx];
        if (row && row.isParent && row.isCollapsed) {
          e.preventDefault();
          handleToggleCollapse(row.spanId);
        }
        return;
      }

      if (e.key === "ArrowLeft" && currentIdx >= 0) {
        const row = visibleRows[currentIdx];
        if (!row) return;
        if (row.isParent && !row.isCollapsed) {
          e.preventDefault();
          handleToggleCollapse(row.spanId);
        } else if (row.parentId) {
          e.preventDefault();
          const parentIdx = visibleRows.findIndex((r) => r.spanId === row.parentId);
          selectSpan(row.parentId);
          if (parentIdx >= 0) {
            ensureRowInView(parentIdx);
          }
        }
        return;
      }

      if (e.key === "e") {
        const nextErrId = findNextErrorSpanId(tree.errorSpanIds, selectedSpanId);
        if (nextErrId) {
          e.preventDefault();
          handleJumpToSpan(nextErrId, true);
        }
      }
    }

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    ensureRowInView,
    handleJumpToSpan,
    handleToggleCollapse,
    selectSpan,
    selectedSpanId,
    tree.errorSpanIds,
    visibleRows,
  ]);

  if (loading) {
    return (
      <div className="mx-auto max-w-[1600px]">
        <WorkbenchSkeleton />
      </div>
    );
  }

  if (error?.isNotFound) {
    return (
      <div className="mx-auto max-w-3xl py-8">
        <EmptyState
          icon={<SearchX className="h-5 w-5 text-[#EF4444]" aria-hidden="true" />}
          title="Trace not found"
          description={`No trace matching ID "${traceId}" exists in the authenticated project.`}
          action={
            <Link
              href="/traces"
              className="inline-flex items-center gap-1.5 rounded-md border border-[#00D9FF]/45 bg-[#00D9FF]/15 px-3.5 py-1.5 text-xs font-medium text-[#00D9FF] hover:bg-[#00D9FF]/25"
            >
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Back to Trace Explorer</span>
            </Link>
          }
        />
      </div>
    );
  }

  if (error || !trace) {
    return (
      <div className="mx-auto max-w-4xl py-6">
        <Card variant="error" role="alert">
          <CardContent className="flex flex-wrap items-center justify-between gap-4 py-4">
            <div className="flex items-start gap-2.5 text-xs text-[#FCA5A5]">
              <AlertCircle
                className="mt-0.5 h-4 w-4 shrink-0 text-[#EF4444]"
                aria-hidden="true"
              />
              <div>
                <div className="font-medium text-[#F1F5F9]">
                  Unable to load trace detail
                </div>
                <p className="mt-0.5">
                  {error?.message ?? "Unexpected error loading trace data."}
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {error?.isAuth ? (
                <Link
                  href="/settings"
                  className="rounded border border-[#243047] bg-[#0B0F17] px-3 py-1.5 text-xs font-medium text-[#CBD5E1] hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
                >
                  Configure API Key
                </Link>
              ) : null}
              <button
                type="button"
                onClick={() => setReloadNonce((n) => n + 1)}
                className="rounded border border-[#EF4444]/50 bg-[#EF4444]/15 px-3 py-1.5 text-xs font-medium text-[#FCA5A5] hover:bg-[#EF4444]/25"
              >
                Retry
              </button>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  const selectedSpan = selectedSpanId
    ? (tree.nodesById[selectedSpanId]?.span ?? null)
    : null;
  const selectedSpanEvents = selectedSpan
    ? (eventsBySpanId[selectedSpan.span_id] ?? [])
    : [];
  const rootFallbackName = tree.roots[0]?.span.name ?? null;

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-4">
      <TraceDetailHeader
        trace={trace}
        resolvedRootName={rootFallbackName}
        errorCount={tree.errorSpanIds.length}
        exporting={exporting}
        onJumpToFirstError={handleJumpToFirstError}
        onExportJson={handleExportJson}
      />

      {exportError ? (
        <div
          role="alert"
          className="flex items-center justify-between gap-3 rounded-lg border border-[#EF4444]/40 bg-[#EF4444]/10 px-4 py-2.5 text-xs text-[#FCA5A5]"
        >
          <div className="flex items-center gap-2">
            <AlertCircle
              className="h-4 w-4 shrink-0 text-[#EF4444]"
              aria-hidden="true"
            />
            <span>{exportError}</span>
          </div>
          <button
            type="button"
            onClick={() => setExportError(null)}
            className="text-[11px] font-medium text-[#FCA5A5] underline hover:text-white"
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {/* 3-Panel Workbench */}
      <div className="grid grid-cols-1 gap-4 lg:h-[calc(100vh-15.5rem)] lg:min-h-[460px] lg:grid-cols-12">
        {/* Left + Center Synchronized Tree + Timeline Waterfall */}
        <section
          aria-label="Execution Tree and Timeline Waterfall"
          className="flex min-h-[380px] flex-col overflow-hidden rounded-lg border border-[#243047] bg-[#161F30] lg:col-span-7"
        >
          <div className="grid shrink-0 grid-cols-[minmax(220px,46%)_1fr] border-b border-[#243047]">
            <ExecutionTreeHeader
              totalSpanCount={tree.totalSpanCount}
              hasCollapsibleParents={hasCollapsibleParents}
              onExpandAll={() => setCollapsedSpanIds(new Set())}
              onCollapseAll={() =>
                setCollapsedSpanIds(collectCollapsibleParentIds(tree))
              }
            />
            <TimelineWaterfallRuler totalDurationMs={tree.totalDurationMs} />
          </div>

          <div
            ref={scrollContainerRef}
            data-testid="synchronized-tree-waterfall-scroll"
            onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
            className="min-h-0 flex-1 overflow-y-auto"
          >
            {visibleRows.length === 0 ? (
              <div className="p-6 text-center text-xs text-[#94A3B8]">
                No spans recorded for this trace.
              </div>
            ) : (
              <div
                role="tree"
                aria-label="Trace spans"
                style={{ height: `${virtualWindow.totalHeight}px` }}
                className="relative w-full"
              >
                <div
                  style={{
                    transform: `translateY(${virtualWindow.offsetTop}px)`,
                  }}
                  className="divide-y divide-[#243047]/60"
                >
                  {renderedRows.map((row) => {
                    const isSelected = row.spanId === selectedSpanId;
                    return (
                      <div
                        key={row.spanId}
                        className="grid grid-cols-[minmax(220px,46%)_1fr]"
                      >
                        <ExecutionTreeRow
                          row={row}
                          isSelected={isSelected}
                          onSelect={(id) => selectSpan(id)}
                          onToggleCollapse={handleToggleCollapse}
                        />
                        <TimelineWaterfallRow
                          row={row}
                          isSelected={isSelected}
                          onSelect={(id) => selectSpan(id)}
                        />
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          <div className="flex shrink-0 items-center justify-between border-t border-[#243047] bg-[#0B0F17]/70 px-3 py-1.5 text-[11px] text-[#64748B]">
            <span className="font-mono-tabular">
              {visibleRows.length} / {tree.totalSpanCount} visible spans
            </span>
            <span className="hidden sm:inline">
              Keys: <kbd className="font-mono-tabular text-[#94A3B8]">j/k</kbd> move ·{" "}
              <kbd className="font-mono-tabular text-[#94A3B8]">←/→</kbd> collapse/expand ·{" "}
              <kbd className="font-mono-tabular text-[#94A3B8]">e</kbd> next error
            </span>
          </div>
        </section>

        {/* Right Panel: Tabbed Span Inspector */}
        <div className="min-h-[420px] lg:col-span-5 lg:min-h-0">
          <SpanInspectorPanel
            traceId={trace.trace_id}
            traceStartMs={tree.traceStartMs}
            span={selectedSpan}
            spanEvents={selectedSpanEvents}
            activeTab={activeTab}
            onTabChange={setActiveTab}
            artifactCache={artifactCache}
            onCacheArtifact={handleCacheArtifact}
          />
        </div>
      </div>
    </div>
  );
}
