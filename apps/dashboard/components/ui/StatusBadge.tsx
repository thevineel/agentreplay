import type { ExecutionStatus } from "@agentreplay/contracts";
import { AlertCircle, Ban, CheckCircle2, HelpCircle } from "lucide-react";

interface StatusBadgeProps {
  status: ExecutionStatus;
  className?: string;
}

const STATUS_STYLES: Record<
  ExecutionStatus,
  {
    label: string;
    classes: string;
    dotClass: string;
    Icon: typeof CheckCircle2;
  }
> = {
  ok: {
    label: "ok",
    classes: "border-[#10B981]/35 bg-[#10B981]/10 text-[#10B981]",
    dotClass: "bg-[#10B981]",
    Icon: CheckCircle2,
  },
  error: {
    label: "error",
    classes: "border-[#EF4444]/45 bg-[#2A1218] text-[#EF4444]",
    dotClass: "bg-[#EF4444]",
    Icon: AlertCircle,
  },
  unset: {
    label: "unset",
    classes: "border-[#F59E0B]/35 bg-[#F59E0B]/10 text-[#F59E0B]",
    dotClass: "bg-[#F59E0B]",
    Icon: HelpCircle,
  },
  cancelled: {
    label: "cancelled",
    classes: "border-[#64748B]/40 bg-[#1C273D] text-[#94A3B8]",
    dotClass: "bg-[#94A3B8]",
    Icon: Ban,
  },
};

export function StatusBadge({ status, className = "" }: StatusBadgeProps) {
  const cfg = STATUS_STYLES[status];
  const Icon = cfg.Icon;

  return (
    <span
      data-status={status}
      className={`font-mono-tabular inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-medium uppercase tracking-wider ${cfg.classes} ${className}`}
    >
      <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
}
