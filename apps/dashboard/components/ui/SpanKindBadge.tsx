import type { SpanKind } from "@agentreplay/contracts";
import { Binary, Bot, Database, GitBranch, Sparkles, Wrench } from "lucide-react";

interface SpanKindBadgeProps {
  kind: SpanKind;
  className?: string;
}

const KIND_STYLES: Record<
  SpanKind,
  {
    label: string;
    classes: string;
    Icon: typeof Bot;
  }
> = {
  agent: {
    label: "agent",
    classes: "border-[#00D9FF]/35 bg-[#00D9FF]/10 text-[#00D9FF]",
    Icon: Bot,
  },
  llm: {
    label: "llm",
    classes: "border-[#818CF8]/35 bg-[#818CF8]/10 text-[#A5B4FC]",
    Icon: Sparkles,
  },
  tool: {
    label: "tool",
    classes: "border-[#F59E0B]/35 bg-[#F59E0B]/10 text-[#F59E0B]",
    Icon: Wrench,
  },
  retriever: {
    label: "retriever",
    classes: "border-[#10B981]/35 bg-[#10B981]/10 text-[#10B981]",
    Icon: Database,
  },
  embedding: {
    label: "embedding",
    classes: "border-[#38BDF8]/35 bg-[#38BDF8]/10 text-[#38BDF8]",
    Icon: Binary,
  },
  chain: {
    label: "chain",
    classes: "border-[#94A3B8]/35 bg-[#1C273D] text-[#CBD5E1]",
    Icon: GitBranch,
  },
};

export function SpanKindBadge({ kind, className = "" }: SpanKindBadgeProps) {
  const cfg = KIND_STYLES[kind];
  const Icon = cfg.Icon;

  return (
    <span
      data-span-kind={kind}
      className={`font-mono-tabular inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-medium uppercase tracking-wider ${cfg.classes} ${className}`}
    >
      <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
}
