"use client";

import { usePathname } from "next/navigation";
import { FolderGit2, Search } from "lucide-react";
import { findRouteMeta } from "@/components/layout/nav";
import type { BackendConnectionState } from "@/components/layout/Sidebar";

interface TopBarProps {
  connectionState: BackendConnectionState;
  onOpenCommandPalette: () => void;
}

export function TopBar({ connectionState, onOpenCommandPalette }: TopBarProps) {
  const pathname = usePathname() ?? "/";
  const activeRoute = findRouteMeta(pathname);
  const isTraceDetail = pathname.startsWith("/traces/") && pathname !== "/traces";

  const pillClasses =
    connectionState === "ready"
      ? "border-[#10B981]/35 bg-[#10B981]/10 text-[#10B981]"
      : connectionState === "degraded"
        ? "border-[#F59E0B]/35 bg-[#F59E0B]/10 text-[#F59E0B]"
        : connectionState === "offline"
          ? "border-[#EF4444]/40 bg-[#2A1218] text-[#EF4444]"
          : "border-[#243047] bg-[#161F30] text-[#94A3B8]";

  const pillText =
    connectionState === "ready"
      ? "API Ready"
      : connectionState === "degraded"
        ? "Degraded"
        : connectionState === "offline"
          ? "Offline"
          : "Checking";

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-4 border-b border-[#243047] bg-[#0B0F17]/95 px-6">
      <div className="flex min-w-0 items-center gap-3">
        <div>
          <h1 className="text-sm font-semibold text-[#F1F5F9]">
            {isTraceDetail ? "Trace Inspector" : activeRoute.label}
          </h1>
          <p className="text-[11px] text-[#64748B]">
            {isTraceDetail ? "Execution timeline and payload details" : activeRoute.description}
          </p>
        </div>
      </div>

      <div className="flex items-center gap-3">
        <div className="hidden items-center gap-1.5 rounded-md border border-[#243047] bg-[#161F30] px-2.5 py-1 text-xs text-[#CBD5E1] md:inline-flex">
          <FolderGit2 className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
          <span className="text-[#64748B]">Project:</span>
          <span className="font-mono-tabular font-medium">support-agent</span>
        </div>

        <button
          type="button"
          onClick={onOpenCommandPalette}
          aria-label="Open command palette"
          className="inline-flex items-center gap-2 rounded-md border border-[#243047] bg-[#161F30] px-3 py-1.5 text-xs text-[#94A3B8] transition-colors hover:border-[#00D9FF]/50 hover:bg-[#1C273D] hover:text-[#F1F5F9] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#00D9FF]"
        >
          <Search className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
          <span className="hidden sm:inline">Search or jump to trace...</span>
          <kbd className="font-mono-tabular rounded border border-[#243047] bg-[#0B0F17] px-1.5 py-0.5 text-[10px] text-[#94A3B8]">
            ⌘K
          </kbd>
        </button>

        <div
          data-testid="topbar-connection-pill"
          className={`font-mono-tabular inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium ${pillClasses}`}
        >
          <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
          <span>{pillText}</span>
        </div>
      </div>
    </header>
  );
}
