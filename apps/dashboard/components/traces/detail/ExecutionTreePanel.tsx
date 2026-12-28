"use client";

import { AlertCircle, ChevronDown, ChevronRight } from "lucide-react";
import { SpanKindBadge } from "@/components/ui/SpanKindBadge";
import type { FlatSpanRow } from "@/lib/trace-tree";

interface ExecutionTreeHeaderProps {
  totalSpanCount: number;
  hasCollapsibleParents: boolean;
  onExpandAll: () => void;
  onCollapseAll: () => void;
}

export function ExecutionTreeHeader({
  totalSpanCount,
  hasCollapsibleParents,
  onExpandAll,
  onCollapseAll,
}: ExecutionTreeHeaderProps) {
  return (
    <div className="flex items-center justify-between gap-2 border-r border-[#243047] bg-[#0B0F17]/95 px-3 py-2">
      <div className="flex items-center gap-2">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-[#94A3B8]">
          Execution Tree
        </span>
        <span className="font-mono-tabular rounded border border-[#243047] bg-[#161F30] px-1.5 py-0.5 text-[10px] text-[#CBD5E1]">
          {totalSpanCount}
        </span>
      </div>

      {hasCollapsibleParents ? (
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onExpandAll}
            className="rounded border border-[#243047] bg-[#161F30] px-2 py-0.5 text-[11px] text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
          >
            Expand all
          </button>
          <button
            type="button"
            onClick={onCollapseAll}
            className="rounded border border-[#243047] bg-[#161F30] px-2 py-0.5 text-[11px] text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
          >
            Collapse all
          </button>
        </div>
      ) : null}
    </div>
  );
}

interface ExecutionTreeRowProps {
  row: FlatSpanRow;
  isSelected: boolean;
  onSelect: (spanId: string) => void;
  onToggleCollapse: (spanId: string) => void;
}

export function ExecutionTreeRow({
  row,
  isSelected,
  onSelect,
  onToggleCollapse,
}: ExecutionTreeRowProps) {
  const indentPx = Math.min(row.depth, 8) * 16;

  return (
    <div
      role="treeitem"
      aria-selected={isSelected}
      aria-expanded={row.isParent ? !row.isCollapsed : undefined}
      data-testid={`tree-row-${row.spanId}`}
      data-selected={isSelected ? "true" : "false"}
      onClick={() => onSelect(row.spanId)}
      className={`flex h-[36px] cursor-pointer items-center gap-1.5 border-r border-l-2 border-[#243047] pr-2.5 pl-2 text-xs transition-colors ${
        isSelected
          ? "border-l-[#00D9FF] bg-[#1C273D]"
          : row.hasError
            ? "border-l-[#EF4444]/80 bg-[#EF4444]/[0.06] hover:bg-[#1C273D]/80"
            : "border-l-transparent hover:bg-[#1C273D]/70"
      }`}
    >
      <div
        className="flex min-w-0 flex-1 items-center gap-1.5"
        style={{ paddingLeft: `${indentPx}px` }}
      >
        {row.depth > 0 ? (
          <span
            aria-hidden="true"
            className="h-5 w-px shrink-0 bg-[#243047]"
          />
        ) : null}

        {row.isParent ? (
          <button
            type="button"
            aria-label={row.isCollapsed ? `Expand ${row.span.name}` : `Collapse ${row.span.name}`}
            onClick={(e) => {
              e.stopPropagation();
              onToggleCollapse(row.spanId);
            }}
            className="flex h-5 w-5 shrink-0 items-center justify-center rounded text-[#94A3B8] hover:bg-[#0B0F17] hover:text-[#F1F5F9]"
          >
            {row.isCollapsed ? (
              <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
            )}
          </button>
        ) : (
          <span className="inline-block h-5 w-5 shrink-0" aria-hidden="true" />
        )}

        <SpanKindBadge kind={row.span.kind} className="px-1.5 py-0 text-[10px]" />

        <span
          title={row.span.name}
          className={`truncate font-medium ${
            row.hasError ? "text-[#FCA5A5]" : "text-[#F1F5F9]"
          }`}
        >
          {row.span.name}
        </span>

        {row.isOrphan ? (
          <span className="font-mono-tabular shrink-0 rounded border border-[#F59E0B]/35 bg-[#F59E0B]/10 px-1 py-0 text-[9px] text-[#F59E0B]">
            orphan
          </span>
        ) : null}
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        {row.hasError ? (
          <AlertCircle
            aria-label="Span failed"
            className="h-3.5 w-3.5 text-[#EF4444]"
          />
        ) : row.isCollapsed && row.hasDescendantError ? (
          <span
            data-testid={`descendant-error-${row.spanId}`}
            title="Contains failed descendant span"
            className="inline-flex items-center gap-1 rounded border border-[#EF4444]/40 bg-[#2A1218] px-1.5 py-0 text-[10px] text-[#FCA5A5]"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-[#EF4444]" aria-hidden="true" />
            <span>err</span>
          </span>
        ) : null}
      </div>
    </div>
  );
}
