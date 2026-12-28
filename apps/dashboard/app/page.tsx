"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertCircle,
  ArrowUpRight,
  Database,
  HardDrive,
  Play,
  RefreshCw,
  Server,
} from "lucide-react";
import { OverviewKpiGrid } from "@/components/overview/OverviewKpiGrid";
import { RecentFailuresPanel } from "@/components/overview/RecentFailuresPanel";
import { Card, CardContent } from "@/components/ui/Card";
import { CardSkeleton } from "@/components/ui/Skeleton";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { AgentReplayAPIError, apiClient } from "@/lib/api";
import type {
  HealthResponse,
  ReadinessResponse,
  SummaryWindow,
  TraceOverviewSummary,
} from "@/lib/types";

const WINDOWS: SummaryWindow[] = ["24h", "7d", "30d"];

export default function OverviewPage() {
  const [windowRange, setWindowRange] = useState<SummaryWindow>("24h");
  const [summary, setSummary] = useState<TraceOverviewSummary | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [summaryError, setSummaryError] = useState<{
    message: string;
    isAuth: boolean;
  } | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  const loadHealth = useCallback(async () => {
    const [healthRes, readyRes] = await Promise.allSettled([
      apiClient.getHealth(),
      apiClient.getReady(),
    ]);
    if (healthRes.status === "fulfilled") {
      setHealth(healthRes.value);
    }
    if (readyRes.status === "fulfilled") {
      setReadiness(readyRes.value);
    }
  }, []);

  const loadSummary = useCallback(async (activeWindow: SummaryWindow) => {
    setLoading(true);
    setSummaryError(null);
    try {
      const data = await apiClient.getTracesSummary(activeWindow);
      setSummary(data);
    } catch (err) {
      const isAuth =
        err instanceof AgentReplayAPIError && (err.status === 401 || err.status === 403);
      setSummary(null);
      setSummaryError({
        message:
          err instanceof Error
            ? err.message
            : "Unable to load workspace metrics from AgentReplay API.",
        isAuth,
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth, refreshTick]);

  useEffect(() => {
    void loadSummary(windowRange);
  }, [loadSummary, refreshTick, windowRange]);

  const services = [
    {
      name: "FastAPI Control Plane",
      status: health?.status === "ok" ? ("ok" as const) : ("error" as const),
      detail: health ? `${health.service} (${health.environment})` : "Checking /health",
      icon: Server,
    },
    {
      name: "PostgreSQL 16",
      status: readiness?.checks.postgres === "ok" ? ("ok" as const) : ("error" as const),
      detail: "Multi-tenant traces & percentile metrics",
      icon: Database,
    },
    {
      name: "Redis 7 Streams",
      status: readiness?.checks.redis === "ok" ? ("ok" as const) : ("error" as const),
      detail: "Idempotency locks & worker queue",
      icon: Activity,
    },
    {
      name: "MinIO / S3 Artifacts",
      status: readiness?.checks.s3 === "ok" ? ("ok" as const) : ("error" as const),
      detail: "Offloaded blobs > 16 KB (SHA-256)",
      icon: HardDrive,
    },
  ];

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-[#F1F5F9]">
            Workspace Overview
          </h2>
          <p className="mt-0.5 text-xs text-[#94A3B8]">
            Tenant-scoped execution volume, latency percentiles, token cost, and recent failures.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Time window"
            className="inline-flex rounded-md border border-[#243047] bg-[#0B0F17] p-0.5"
          >
            {WINDOWS.map((win) => {
              const active = win === windowRange;
              return (
                <button
                  key={win}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setWindowRange(win)}
                  className={`font-mono-tabular rounded px-2.5 py-1 text-xs font-medium transition-colors ${
                    active
                      ? "bg-[#161F30] text-[#00D9FF] shadow-sm"
                      : "text-[#94A3B8] hover:text-[#F1F5F9]"
                  }`}
                >
                  {win}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            onClick={() => setRefreshTick((t) => t + 1)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-md border border-[#243047] bg-[#161F30] px-3 py-1.5 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:bg-[#1C273D] hover:text-[#F1F5F9] disabled:opacity-60"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 text-[#00D9FF] ${loading ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            <span>Refresh</span>
          </button>

          <Link
            href="/traces"
            className="inline-flex items-center gap-1.5 rounded-md border border-[#243047] bg-[#161F30] px-3 py-1.5 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:bg-[#1C273D] hover:text-[#F1F5F9]"
          >
            <span>Browse Traces</span>
            <ArrowUpRight className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
          </Link>

          <Link
            href="/replay"
            className="inline-flex items-center gap-1.5 rounded-md border border-[#00D9FF]/40 bg-[#00D9FF]/10 px-3 py-1.5 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/20"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Replay Studio</span>
          </Link>
        </div>
      </div>

      {summaryError ? (
        <Card variant="error" role="alert">
          <CardContent className="flex flex-wrap items-center justify-between gap-4 py-3.5">
            <div className="flex items-start gap-2.5 text-xs text-[#FCA5A5]">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#EF4444]" aria-hidden="true" />
              <div>
                <div className="font-medium text-[#F1F5F9]">Unable to load trace summary</div>
                <p className="mt-0.5">{summaryError.message}</p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              {summaryError.isAuth ? (
                <Link
                  href="/settings"
                  className="rounded border border-[#243047] bg-[#0B0F17] px-3 py-1.5 text-xs font-medium text-[#CBD5E1] hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
                >
                  Configure API Key
                </Link>
              ) : null}
              <button
                type="button"
                onClick={() => setRefreshTick((t) => t + 1)}
                className="rounded border border-[#EF4444]/50 bg-[#EF4444]/15 px-3 py-1.5 text-xs font-medium text-[#FCA5A5] transition-colors hover:bg-[#EF4444]/25"
              >
                Retry
              </button>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {loading ? (
        <div
          data-testid="overview-kpi-skeletons"
          className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4"
        >
          {Array.from({ length: 4 }).map((_, idx) => (
            <CardSkeleton key={idx} />
          ))}
        </div>
      ) : summary ? (
        <>
          <OverviewKpiGrid summary={summary} />
          <RecentFailuresPanel failures={summary.recent_failures} window={summary.window} />
        </>
      ) : null}

      <div className="space-y-2.5">
        <h3 className="text-[11px] font-medium uppercase tracking-wider text-[#64748B]">
          Local Stack Health
        </h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {services.map((svc) => {
            const Icon = svc.icon;
            return (
              <Card key={svc.name}>
                <CardContent className="space-y-2 py-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 text-xs font-medium text-[#CBD5E1]">
                      <Icon className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
                      <span>{svc.name}</span>
                    </div>
                    <StatusBadge status={svc.status} />
                  </div>
                  <p className="font-mono-tabular text-[11px] text-[#94A3B8]">{svc.detail}</p>
                </CardContent>
              </Card>
            );
          })}
        </div>
      </div>
    </div>
  );
}
