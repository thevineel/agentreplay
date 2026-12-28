"use client";

import type { RefObject } from "react";
import { RotateCcw, Search } from "lucide-react";
import type { TraceFilterState } from "@/lib/trace-filters";
import type { ExecutionStatus } from "@/lib/types";

interface TraceFilterBarProps {
  filters: TraceFilterState;
  hasActiveFilters: boolean;
  searchInputRef: RefObject<HTMLInputElement | null>;
  onChange: (patch: Partial<TraceFilterState>, immediate?: boolean) => void;
  onReset: () => void;
}

const STATUS_OPTIONS: Array<{ value: "" | ExecutionStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "ok", label: "OK" },
  { value: "error", label: "Error" },
  { value: "unset", label: "Unset" },
  { value: "cancelled", label: "Cancelled" },
];

export function TraceFilterBar({
  filters,
  hasActiveFilters,
  searchInputRef,
  onChange,
  onReset,
}: TraceFilterBarProps) {
  return (
    <div className="rounded-lg border border-[#243047] bg-[#161F30] p-3.5">
      <div className="grid grid-cols-1 gap-2.5 md:grid-cols-12">
        <div className="relative md:col-span-4">
          <Search
            className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-[#64748B]"
            aria-hidden="true"
          />
          <input
            ref={searchInputRef}
            type="text"
            aria-label="Search traces"
            value={filters.q}
            onChange={(e) => onChange({ q: e.target.value }, false)}
            placeholder="Search span name, trace ID, or session..."
            className="w-full rounded-md border border-[#243047] bg-[#0B0F17] py-1.5 pr-8 pl-8 text-xs text-[#F1F5F9] placeholder-[#64748B] focus:border-[#00D9FF] focus:outline-none"
          />
          <kbd
            aria-hidden="true"
            className="font-mono-tabular pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 rounded border border-[#243047] bg-[#161F30] px-1.5 py-0.5 text-[10px] text-[#94A3B8]"
          >
            /
          </kbd>
        </div>

        <div className="md:col-span-2">
          <select
            aria-label="Filter by status"
            value={filters.status}
            onChange={(e) =>
              onChange({ status: e.target.value as "" | ExecutionStatus }, true)
            }
            className="w-full rounded-md border border-[#243047] bg-[#0B0F17] px-2.5 py-1.5 text-xs text-[#F1F5F9] focus:border-[#00D9FF] focus:outline-none"
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt.label} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="md:col-span-2">
          <input
            type="text"
            aria-label="Filter by model"
            value={filters.model}
            onChange={(e) => onChange({ model: e.target.value }, false)}
            placeholder="Model (e.g. gpt-4o-mini)"
            className="font-mono-tabular w-full rounded-md border border-[#243047] bg-[#0B0F17] px-2.5 py-1.5 text-xs text-[#F1F5F9] placeholder-[#64748B] focus:border-[#00D9FF] focus:outline-none"
          />
        </div>

        <div className="md:col-span-2">
          <input
            type="text"
            aria-label="Filter by session ID"
            value={filters.session_id}
            onChange={(e) => onChange({ session_id: e.target.value }, false)}
            placeholder="Session UUID"
            className="font-mono-tabular w-full rounded-md border border-[#243047] bg-[#0B0F17] px-2.5 py-1.5 text-xs text-[#F1F5F9] placeholder-[#64748B] focus:border-[#00D9FF] focus:outline-none"
          />
        </div>

        <div className="md:col-span-2">
          <input
            type="number"
            min={0}
            step={50}
            aria-label="Minimum duration ms"
            value={filters.min_duration_ms}
            onChange={(e) => onChange({ min_duration_ms: e.target.value }, false)}
            placeholder="Min ms (e.g. 500)"
            className="font-mono-tabular w-full rounded-md border border-[#243047] bg-[#0B0F17] px-2.5 py-1.5 text-xs text-[#F1F5F9] placeholder-[#64748B] focus:border-[#00D9FF] focus:outline-none"
          />
        </div>
      </div>

      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-[#243047]/80 pt-2.5">
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-[#94A3B8]">
          <label className="inline-flex items-center gap-1.5">
            <span>From</span>
            <input
              type="datetime-local"
              aria-label="Started after"
              value={filters.from}
              onChange={(e) => onChange({ from: e.target.value }, true)}
              className="font-mono-tabular rounded border border-[#243047] bg-[#0B0F17] px-2 py-1 text-[11px] text-[#CBD5E1] focus:border-[#00D9FF] focus:outline-none"
            />
          </label>
          <label className="inline-flex items-center gap-1.5">
            <span>To</span>
            <input
              type="datetime-local"
              aria-label="Started before"
              value={filters.to}
              onChange={(e) => onChange({ to: e.target.value }, true)}
              className="font-mono-tabular rounded border border-[#243047] bg-[#0B0F17] px-2 py-1 text-[11px] text-[#CBD5E1] focus:border-[#00D9FF] focus:outline-none"
            />
          </label>
        </div>

        <div className="flex items-center gap-3">
          <span className="hidden text-[11px] text-[#64748B] lg:inline">
            Keys: <kbd className="font-mono-tabular text-[#94A3B8]">j/k</kbd> move ·{" "}
            <kbd className="font-mono-tabular text-[#94A3B8]">Enter</kbd> inspect ·{" "}
            <kbd className="font-mono-tabular text-[#94A3B8]">Esc</kbd> clear
          </span>
          {hasActiveFilters ? (
            <button
              type="button"
              onClick={onReset}
              className="inline-flex items-center gap-1.5 rounded border border-[#243047] bg-[#0B0F17] px-2.5 py-1 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
            >
              <RotateCcw className="h-3 w-3 text-[#00D9FF]" aria-hidden="true" />
              <span>Reset filters</span>
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
