"use client";

import { useEffect, useState, type MouseEvent } from "react";
import { Check, Copy } from "lucide-react";

interface MonoIdProps {
  id: string;
  prefixLength?: number;
  suffixLength?: number;
  className?: string;
}

export function truncateUuid(id: string, prefixLength = 8, suffixLength = 4): string {
  if (id.length <= prefixLength + suffixLength + 1) {
    return id;
  }
  return `${id.slice(0, prefixLength)}…${id.slice(-suffixLength)}`;
}

export function MonoId({
  id,
  prefixLength = 8,
  suffixLength = 4,
  className = "",
}: MonoIdProps) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), 1800);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function handleCopy(e: MouseEvent<HTMLButtonElement>) {
    e.stopPropagation();
    try {
      await navigator.clipboard.writeText(id);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <span className={`group relative inline-flex items-center gap-1.5 ${className}`}>
      <button
        type="button"
        onClick={handleCopy}
        title={copied ? "Copied!" : `Copy ${id}`}
        aria-label={`Copy ID ${id}`}
        className="font-mono-tabular inline-flex items-center gap-1.5 rounded border border-[#243047] bg-[#0B0F17]/80 px-2 py-0.5 text-xs text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:bg-[#1C273D] hover:text-[#F1F5F9] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#00D9FF]"
      >
        <span>{truncateUuid(id, prefixLength, suffixLength)}</span>
        {copied ? (
          <Check className="h-3 w-3 text-[#10B981]" aria-hidden="true" />
        ) : (
          <Copy
            className="h-3 w-3 text-[#64748B] transition-colors group-hover:text-[#00D9FF]"
            aria-hidden="true"
          />
        )}
      </button>
      <span
        role="status"
        className={`font-mono-tabular pointer-events-none absolute -top-8 left-1/2 z-20 -translate-x-1/2 whitespace-nowrap rounded border px-2 py-0.5 text-[11px] shadow-lg transition-opacity ${
          copied
            ? "border-[#10B981]/50 bg-[#0B0F17] text-[#10B981] opacity-100"
            : "border-[#243047] bg-[#0B0F17] text-[#94A3B8] opacity-0 group-hover:opacity-100"
        }`}
      >
        {copied ? "Copied!" : id}
      </span>
    </span>
  );
}
