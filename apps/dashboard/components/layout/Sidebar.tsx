"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Terminal } from "lucide-react";
import { NAV_ITEMS, isRouteActive } from "@/components/layout/nav";
import type { ReadinessResponse } from "@/lib/types";

export type BackendConnectionState = "checking" | "ready" | "degraded" | "offline";

interface SidebarProps {
  connectionState: BackendConnectionState;
  readiness: ReadinessResponse | null;
}

export function Sidebar({ connectionState, readiness }: SidebarProps) {
  const pathname = usePathname() ?? "/";

  const statusMeta =
    connectionState === "ready"
      ? {
          label: "Backend Ready",
          dotClass: "bg-[#10B981] shadow-[0_0_8px_rgba(16,185,129,0.6)]",
          textClass: "text-[#10B981]",
        }
      : connectionState === "degraded"
        ? {
            label: "Backend Degraded",
            dotClass: "bg-[#F59E0B]",
            textClass: "text-[#F59E0B]",
          }
        : connectionState === "offline"
          ? {
              label: "Backend Offline",
              dotClass: "bg-[#EF4444]",
              textClass: "text-[#EF4444]",
            }
          : {
              label: "Connecting...",
              dotClass: "bg-[#00D9FF] animate-pulse",
              textClass: "text-[#94A3B8]",
            };

  return (
    <aside
      aria-label="Primary Navigation"
      className="flex h-full w-64 shrink-0 flex-col border-r border-[#243047] bg-[#0B0F17]"
    >
      <div className="border-b border-[#243047] px-4 py-4">
        <Link href="/" className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-md border border-[#00D9FF]/40 bg-[#161F30] text-[#00D9FF]">
            <Terminal className="h-4 w-4" aria-hidden="true" />
          </div>
          <div>
            <div className="font-mono-tabular text-sm font-semibold tracking-wider text-[#F1F5F9]">
              AGENTREPLAY
            </div>
            <div className="mt-0.5 inline-flex items-center rounded border border-[#243047] bg-[#161F30] px-1.5 py-0.5 text-[10px] font-medium text-[#94A3B8]">
              Local workspace
            </div>
          </div>
        </Link>
      </div>

      <nav className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
        {NAV_ITEMS.map((item) => {
          const active = isRouteActive(pathname, item.href);
          const Icon = item.icon;
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? "page" : undefined}
              className={`group flex items-start gap-3 rounded-md border px-3 py-2 transition-colors ${
                active
                  ? "border-[#00D9FF]/40 bg-[#1C273D] text-[#F1F5F9]"
                  : "border-transparent text-[#94A3B8] hover:border-[#243047] hover:bg-[#161F30] hover:text-[#F1F5F9]"
              }`}
            >
              <Icon
                className={`mt-0.5 h-4 w-4 shrink-0 ${
                  active ? "text-[#00D9FF]" : "text-[#64748B] group-hover:text-[#94A3B8]"
                }`}
                aria-hidden="true"
              />
              <div className="min-w-0 flex-1">
                <div className="text-[13px] font-medium leading-tight">{item.label}</div>
                <div className="mt-0.5 truncate text-[11px] text-[#64748B]">
                  {item.description}
                </div>
              </div>
            </Link>
          );
        })}
      </nav>

      <div className="border-t border-[#243047] p-3">
        <div
          data-testid="sidebar-readiness-indicator"
          className="rounded-md border border-[#243047] bg-[#161F30] px-3 py-2.5"
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className={`h-2 w-2 rounded-full ${statusMeta.dotClass}`} aria-hidden="true" />
              <span className={`text-xs font-medium ${statusMeta.textClass}`}>
                {statusMeta.label}
              </span>
            </div>
            <span className="font-mono-tabular text-[10px] text-[#64748B]">/ready</span>
          </div>
          {readiness ? (
            <div className="font-mono-tabular mt-2 grid grid-cols-3 gap-1 text-[10px] text-[#94A3B8]">
              <span className="rounded bg-[#0B0F17] px-1.5 py-0.5 text-center">
                PG:{readiness.checks.postgres}
              </span>
              <span className="rounded bg-[#0B0F17] px-1.5 py-0.5 text-center">
                RD:{readiness.checks.redis}
              </span>
              <span className="rounded bg-[#0B0F17] px-1.5 py-0.5 text-center">
                S3:{readiness.checks.s3}
              </span>
            </div>
          ) : null}
        </div>
      </div>
    </aside>
  );
}
