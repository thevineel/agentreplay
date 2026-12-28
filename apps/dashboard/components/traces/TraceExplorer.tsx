"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Activity, AlertCircle, RefreshCw, SearchX } from "lucide-react";
import { Card, CardContent } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { Skeleton } from "@/components/ui/Skeleton";
import { TraceFilterBar } from "@/components/traces/TraceFilterBar";
import { TraceTable } from "@/components/traces/TraceTable";
import { AgentReplayAPIError, apiClient } from "@/lib/api";
import {
  EMPTY_TRACE_FILTERS,
  hasActiveTraceFilters,
  parseTraceFilters,
  serializeTraceFilters,
  toTraceListParams,
  type TraceFilterState,
} from "@/lib/trace-filters";
import type { TraceSummaryItem } from "@/lib/types";

const PAGE_SIZE = 25;

function TraceTableSkeleton() {
  return (
    <div
      data-testid="trace-table-skeleton"
      className="space-y-2 rounded-lg border border-[#243047] bg-[#161F30] p-4"
    >
      {Array.from({ length: 8 }).map((_, idx) => (
        <div key={idx} className="grid grid-cols-12 items-center gap-3 py-1.5">
          <Skeleton className="col-span-1 h-5" />
          <Skeleton className="col-span-4 h-4" />
          <Skeleton className="col-span-2 h-5" />
          <Skeleton className="col-span-2 h-4" />
          <Skeleton className="col-span-1 h-4" />
          <Skeleton className="col-span-1 h-4" />
          <Skeleton className="col-span-1 h-4" />
        </div>
      ))}
    </div>
  );
}

export function TraceExplorer() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const debounceTimerRef = useRef<number | null>(null);

  const urlSearchString = searchParams.toString();
  const urlFilters = useMemo(
    () => parseTraceFilters(new URLSearchParams(urlSearchString)),
    [urlSearchString],
  );

  const [draftFilters, setDraftFilters] = useState<TraceFilterState>(urlFilters);
  const [traces, setTraces] = useState<TraceSummaryItem[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<{ message: string; isAuth: boolean } | null>(null);
  const [selectedIndex, setSelectedIndex] = useState<number>(-1);
  const [reloadNonce, setReloadNonce] = useState(0);

  // Sync draft controls whenever browser back/forward or CommandPalette updates URL params.
  useEffect(() => {
    setDraftFilters(urlFilters);
  }, [urlFilters]);

  const commitFiltersToUrl = useCallback(
    (nextFilters: TraceFilterState) => {
      const qs = serializeTraceFilters(nextFilters);
      router.replace(qs ? `/traces?${qs}` : "/traces", { scroll: false });
    },
    [router],
  );

  const handleFilterChange = useCallback(
    (patch: Partial<TraceFilterState>, immediate = false) => {
      const nextFilters: TraceFilterState = { ...draftFilters, ...patch };
      setDraftFilters(nextFilters);
      setSelectedIndex(-1);

      if (debounceTimerRef.current !== null) {
        window.clearTimeout(debounceTimerRef.current);
        debounceTimerRef.current = null;
      }

      if (immediate) {
        commitFiltersToUrl(nextFilters);
      } else {
        debounceTimerRef.current = window.setTimeout(() => {
          commitFiltersToUrl(nextFilters);
        }, 250);
      }
    },
    [commitFiltersToUrl, draftFilters],
  );

  const handleResetFilters = useCallback(() => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    setDraftFilters(EMPTY_TRACE_FILTERS);
    setSelectedIndex(-1);
    router.replace("/traces", { scroll: false });
  }, [router]);

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current !== null) {
        window.clearTimeout(debounceTimerRef.current);
      }
    };
  }, []);

  // Fetch initial page whenever URL filters change or Retry is triggered.
  useEffect(() => {
    let active = true;
    async function loadFirstPage() {
      setLoading(true);
      setError(null);
      try {
        const res = await apiClient.listTraces(
          toTraceListParams(urlFilters, { limit: PAGE_SIZE }),
        );
        if (!active) return;
        setTraces(res.items);
        setNextCursor(res.next_cursor);
        setHasMore(res.has_more);
        setSelectedIndex(-1);
      } catch (err) {
        if (!active) return;
        const isAuth =
          err instanceof AgentReplayAPIError && (err.status === 401 || err.status === 403);
        setError({
          message:
            err instanceof Error ? err.message : "Failed to load traces from AgentReplay API.",
          isAuth,
        });
      } finally {
        if (active) {
          setLoading(false);
        }
      }
    }
    void loadFirstPage();
    return () => {
      active = false;
    };
  }, [urlFilters, reloadNonce]);

  async function handleLoadMore() {
    if (!nextCursor || loadingMore) {
      return;
    }
    setLoadingMore(true);
    setError(null);
    try {
      const res = await apiClient.listTraces(
        toTraceListParams(urlFilters, { limit: PAGE_SIZE, cursor: nextCursor }),
      );
      setTraces((prev) => {
        const seen = new Set(prev.map((item) => item.trace_id));
        const appended = res.items.filter((item) => !seen.has(item.trace_id));
        return [...prev, ...appended];
      });
      setNextCursor(res.next_cursor);
      setHasMore(res.has_more);
    } catch (err) {
      const isAuth =
        err instanceof AgentReplayAPIError && (err.status === 401 || err.status === 403);
      setError({
        message:
          err instanceof Error ? err.message : "Failed to load additional traces.",
        isAuth,
      });
    } finally {
      setLoadingMore(false);
    }
  }

  // Keyboard shortcuts: / focuses search, j/k or arrows navigate rows, Enter opens trace, Escape clears/blurs.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.metaKey || e.ctrlKey || e.altKey) {
        return;
      }

      const target = e.target as HTMLElement | null;
      const tagName =
        typeof target?.tagName === "string" ? target.tagName.toLowerCase() : "";
      const isTypingContext =
        tagName === "input" ||
        tagName === "textarea" ||
        tagName === "select" ||
        Boolean(target?.isContentEditable);

      if (e.key === "Escape") {
        if (isTypingContext && target) {
          target.blur();
          return;
        }
        if (selectedIndex !== -1) {
          setSelectedIndex(-1);
        }
        return;
      }

      if (e.key === "/" && !isTypingContext) {
        e.preventDefault();
        window.requestAnimationFrame(() => {
          searchInputRef.current?.focus();
        });
        return;
      }

      if (isTypingContext) {
        return;
      }

      if (e.key === "j" || e.key === "ArrowDown") {
        if (traces.length === 0) return;
        e.preventDefault();
        setSelectedIndex((prev) => (prev < traces.length - 1 ? prev + 1 : prev));
        return;
      }

      if (e.key === "k" || e.key === "ArrowUp") {
        if (traces.length === 0) return;
        e.preventDefault();
        setSelectedIndex((prev) => {
          if (prev <= 0) return 0;
          return prev - 1;
        });
        return;
      }

      if (e.key === "Enter" && selectedIndex >= 0 && selectedIndex < traces.length) {
        if (tagName === "a" || tagName === "button") {
          return;
        }
        const chosen = traces[selectedIndex];
        if (chosen) {
          e.preventDefault();
          router.push(`/traces/${chosen.trace_id}`);
        }
      }
    }

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [router, selectedIndex, traces]);

  const activeFilters = hasActiveTraceFilters(urlFilters);

  return (
    <div className="mx-auto max-w-6xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-[#F1F5F9]">
            Trace Explorer
          </h2>
          <p className="mt-0.5 text-xs text-[#94A3B8]">
            Tenant-scoped execution history ordered by latest start time with cursor pagination.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <span
            data-testid="loaded-trace-count"
            className="font-mono-tabular rounded border border-[#243047] bg-[#161F30] px-2.5 py-1 text-xs text-[#CBD5E1]"
          >
            {traces.length} loaded{hasMore ? "+" : ""}
          </span>
          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#243047] bg-[#161F30] px-2.5 py-1.5 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:bg-[#1C273D] hover:text-[#F1F5F9] disabled:opacity-60"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 text-[#00D9FF] ${loading ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      <TraceFilterBar
        filters={draftFilters}
        hasActiveFilters={hasActiveTraceFilters(draftFilters) || activeFilters}
        searchInputRef={searchInputRef}
        onChange={handleFilterChange}
        onReset={handleResetFilters}
      />

      {error ? (
        <Card variant="error" role="alert">
          <CardContent className="flex flex-wrap items-center justify-between gap-4 py-4">
            <div className="flex items-start gap-2.5 text-xs text-[#FCA5A5]">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#EF4444]" aria-hidden="true" />
              <div>
                <div className="font-medium text-[#F1F5F9]">Unable to load traces</div>
                <p className="mt-0.5">{error.message}</p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {error.isAuth ? (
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
                className="rounded border border-[#EF4444]/50 bg-[#EF4444]/15 px-3 py-1.5 text-xs font-medium text-[#FCA5A5] transition-colors hover:bg-[#EF4444]/25"
              >
                Retry
              </button>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {loading ? (
        <TraceTableSkeleton />
      ) : traces.length === 0 && !error ? (
        activeFilters ? (
          <EmptyState
            icon={<SearchX className="h-5 w-5" aria-hidden="true" />}
            title="No traces match your filters"
            description="Adjust your search query, status, model, or time window to inspect matching runs."
            action={
              <button
                type="button"
                onClick={handleResetFilters}
                className="rounded-md border border-[#00D9FF]/40 bg-[#00D9FF]/10 px-3 py-1.5 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/20"
              >
                Reset filters
              </button>
            }
          />
        ) : (
          <EmptyState
            icon={<Activity className="h-5 w-5" aria-hidden="true" />}
            title="No traces recorded yet"
            description="Send telemetry using the Python SDK or run the demo seeder script to populate this workspace."
            codeHint="uv run python examples/seed_demo_traces.py"
          />
        )
      ) : (
        <div className="space-y-3">
          <TraceTable
            traces={traces}
            selectedIndex={selectedIndex}
            onSelectIndex={setSelectedIndex}
          />

          <div className="flex items-center justify-between text-xs text-[#94A3B8]">
            <span className="font-mono-tabular">
              Showing {traces.length} trace{traces.length === 1 ? "" : "s"}
              {hasMore ? " (more available)" : " (end of results)"}
            </span>
            {hasMore ? (
              <button
                type="button"
                onClick={() => void handleLoadMore()}
                disabled={loadingMore}
                className="inline-flex items-center gap-1.5 rounded-md border border-[#00D9FF]/45 bg-[#00D9FF]/10 px-3.5 py-1.5 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/20 disabled:opacity-60"
              >
                {loadingMore ? "Loading..." : "Load more"}
              </button>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
