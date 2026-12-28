"use client";

import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, CornerDownLeft, Search, Sparkles } from "lucide-react";
import { NAV_ITEMS } from "@/components/layout/nav";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
}

interface PaletteOption {
  id: string;
  label: string;
  description: string;
  href: string;
  badge: string;
  isTraceJump?: boolean;
}

const TRACE_ID_PATTERN = /^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$/;
const TRACE_PREFIX_PATTERN = /^[0-9a-fA-F-]{8,36}$/;

export function CommandPalette({ open, onClose }: CommandPaletteProps) {
  const router = useRouter();
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(0);

  useEffect(() => {
    if (open) {
      setQuery("");
      setSelectedIndex(0);
      const timer = window.setTimeout(() => inputRef.current?.focus(), 0);
      return () => window.clearTimeout(timer);
    }
    return undefined;
  }, [open]);

  const options = useMemo<PaletteOption[]>(() => {
    const trimmed = query.trim();
    const q = trimmed.toLowerCase();

    const routeOptions: PaletteOption[] = NAV_ITEMS.filter(
      (item) =>
        !q ||
        item.label.toLowerCase().includes(q) ||
        item.description.toLowerCase().includes(q) ||
        item.href.toLowerCase().includes(q),
    ).map((item) => ({
      id: `route:${item.href}`,
      label: item.label,
      description: item.description,
      href: item.href,
      badge: item.href,
    }));

    if (TRACE_ID_PATTERN.test(trimmed) || TRACE_PREFIX_PATTERN.test(trimmed)) {
      routeOptions.unshift({
        id: `trace:${trimmed}`,
        label: `Jump to Trace ${trimmed}`,
        description: "Open trace execution timeline & spans",
        href: `/traces/${encodeURIComponent(trimmed)}`,
        badge: "TRACE ID",
        isTraceJump: true,
      });
    }

    return routeOptions;
  }, [query]);

  useEffect(() => {
    setSelectedIndex(0);
  }, [options.length]);

  if (!open) {
    return null;
  }

  function navigateTo(option: PaletteOption | undefined) {
    if (!option) {
      return;
    }
    onClose();
    router.push(option.href);
  }

  function handleKeyDown(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelectedIndex((prev) => (options.length === 0 ? 0 : (prev + 1) % options.length));
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelectedIndex((prev) =>
        options.length === 0 ? 0 : (prev - 1 + options.length) % options.length,
      );
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      navigateTo(options[selectedIndex]);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Command Palette"
      onKeyDown={handleKeyDown}
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/70 px-4 pt-24 backdrop-blur-xs"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="w-full max-w-xl overflow-hidden rounded-xl border border-[#243047] bg-[#161F30] shadow-2xl">
        <div className="flex items-center gap-3 border-b border-[#243047] px-4 py-3">
          <Search className="h-4 w-4 shrink-0 text-[#00D9FF]" aria-hidden="true" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Navigate to a view or paste a trace UUID..."
            aria-label="Command palette search"
            className="w-full bg-transparent text-sm text-[#F1F5F9] placeholder-[#64748B] focus:outline-none"
          />
          <kbd className="font-mono-tabular rounded border border-[#243047] bg-[#0B0F17] px-1.5 py-0.5 text-[10px] text-[#94A3B8]">
            ESC
          </kbd>
        </div>

        <ul className="max-h-80 overflow-y-auto p-2" role="listbox">
          {options.length === 0 ? (
            <li className="px-3 py-8 text-center text-xs text-[#64748B]">
              No matching views or trace IDs.
            </li>
          ) : (
            options.map((option, idx) => {
              const selected = idx === selectedIndex;
              return (
                <li key={option.id} role="option" aria-selected={selected}>
                  <button
                    type="button"
                    onMouseEnter={() => setSelectedIndex(idx)}
                    onClick={() => navigateTo(option)}
                    className={`flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2.5 text-left transition-colors ${
                      selected
                        ? "bg-[#1C273D] text-[#F1F5F9]"
                        : "text-[#CBD5E1] hover:bg-[#1C273D]/60"
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      {option.isTraceJump ? (
                        <Sparkles className="h-4 w-4 shrink-0 text-[#00D9FF]" aria-hidden="true" />
                      ) : (
                        <ArrowRight
                          className={`h-4 w-4 shrink-0 ${
                            selected ? "text-[#00D9FF]" : "text-[#64748B]"
                          }`}
                          aria-hidden="true"
                        />
                      )}
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium">{option.label}</div>
                        <div className="truncate text-xs text-[#94A3B8]">
                          {option.description}
                        </div>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      <span className="font-mono-tabular rounded border border-[#243047] bg-[#0B0F17] px-2 py-0.5 text-[10px] text-[#94A3B8]">
                        {option.badge}
                      </span>
                      {selected ? (
                        <CornerDownLeft className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
                      ) : null}
                    </div>
                  </button>
                </li>
              );
            })
          )}
        </ul>
      </div>
    </div>
  );
}
