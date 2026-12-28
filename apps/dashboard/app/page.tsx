"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Activity, ArrowUpRight, Database, HardDrive, Play, Server, ShieldCheck } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { MonoId } from "@/components/ui/MonoId";
import { CardSkeleton } from "@/components/ui/Skeleton";
import { SpanKindBadge } from "@/components/ui/SpanKindBadge";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { apiClient } from "@/lib/api";
import type { HealthResponse, ReadinessResponse } from "@/lib/types";

export default function OverviewPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    async function load() {
      try {
        const [h, r] = await Promise.all([apiClient.getHealth(), apiClient.getReady()]);
        if (!mounted) return;
        setHealth(h);
        setReadiness(r);
        setErrorMessage(null);
      } catch (err) {
        if (!mounted) return;
        setErrorMessage(
          err instanceof Error ? err.message : "Unable to reach backend services.",
        );
      } finally {
        if (mounted) {
          setLoading(false);
        }
      }
    }
    void load();
    return () => {
      mounted = false;
    };
  }, []);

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
      detail: "Multi-tenant traces, spans & evaluations",
      icon: Database,
    },
    {
      name: "Redis 7 Streams",
      status: readiness?.checks.redis === "ok" ? ("ok" as const) : ("error" as const),
      detail: "Idempotency locks & worker job queue",
      icon: Activity,
    },
    {
      name: "MinIO / S3 Artifacts",
      status: readiness?.checks.s3 === "ok" ? ("ok" as const) : ("error" as const),
      detail: "Payloads > 16 KB (SHA-256 verified)",
      icon: HardDrive,
    },
  ];

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-[#F1F5F9]">
            System Health &amp; Workspace Overview
          </h2>
          <p className="mt-0.5 text-xs text-[#94A3B8]">
            Local-first observability &amp; deterministic replay control plane.
          </p>
        </div>
        <div className="flex items-center gap-2">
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

      {errorMessage ? (
        <Card variant="error">
          <CardContent className="flex items-center justify-between gap-4 py-3 text-xs text-[#FCA5A5]">
            <span>{errorMessage}</span>
            <span className="font-mono-tabular text-[11px] text-[#EF4444]">
              Check make up / :8000
            </span>
          </CardContent>
        </Card>
      ) : null}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {loading
          ? Array.from({ length: 4 }).map((_, idx) => <CardSkeleton key={idx} />)
          : services.map((svc) => {
              const Icon = svc.icon;
              return (
                <Card key={svc.name}>
                  <CardContent className="space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-xs font-medium text-[#CBD5E1]">
                        <Icon className="h-4 w-4 text-[#00D9FF]" aria-hidden="true" />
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

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Contract &amp; Design Tokens (`v1.0`)</CardTitle>
            <CardDescription>
              Aligned with OpenTelemetry + OpenInference span kinds and deterministic IDs.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div>
              <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-[#64748B]">
                Execution Statuses
              </div>
              <div className="flex flex-wrap gap-2">
                <StatusBadge status="ok" />
                <StatusBadge status="error" />
                <StatusBadge status="unset" />
                <StatusBadge status="cancelled" />
              </div>
            </div>
            <div>
              <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-[#64748B]">
                OpenInference Span Kinds
              </div>
              <div className="flex flex-wrap gap-2">
                <SpanKindBadge kind="agent" />
                <SpanKindBadge kind="llm" />
                <SpanKindBadge kind="tool" />
                <SpanKindBadge kind="retriever" />
                <SpanKindBadge kind="embedding" />
                <SpanKindBadge kind="chain" />
              </div>
            </div>
            <div>
              <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-[#64748B]">
                Sample Monospaced UUID Copy Target
              </div>
              <MonoId id="01940f2a-3333-7000-8000-000000000003" />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Platform Safety &amp; Security Invariants</CardTitle>
            <CardDescription>
              Enforced across Python SDK, FastAPI ingestion, and Replay Studio.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-xs text-[#CBD5E1]">
            <div className="flex items-start gap-2.5 rounded-md border border-[#243047] bg-[#0B0F17] p-3">
              <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-[#10B981]" aria-hidden="true" />
              <div>
                <div className="font-medium text-[#F1F5F9]">SDK-Side Redaction &amp; Hashed Keys</div>
                <p className="mt-0.5 text-[#94A3B8]">
                  Sensitive payloads are scrubbed prior to transport, and dashboard proxy requests
                  inject <code className="font-mono-tabular text-[#00D9FF]">AGENTREPLAY_API_KEY</code>{" "}
                  strictly on the Next.js server.
                </p>
              </div>
            </div>
            <div className="flex items-start gap-2.5 rounded-md border border-[#F59E0B]/35 bg-[#F59E0B]/10 p-3">
              <Play className="mt-0.5 h-4 w-4 shrink-0 text-[#F59E0B]" aria-hidden="true" />
              <div>
                <div className="font-medium text-[#F1F5F9]">Mode A (Recorded / Offline) Default</div>
                <p className="mt-0.5 text-[#CBD5E1]">
                  Live side-effects (payments, emails, deletes, external writes) remain blocked
                  unless explicitly allowlisted under strict token &amp; cost caps.
                </p>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
