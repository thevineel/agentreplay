"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { Sidebar, type BackendConnectionState } from "@/components/layout/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { apiClient } from "@/lib/api";
import type { ReadinessResponse } from "@/lib/types";

interface AppShellProps {
  children: ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [connectionState, setConnectionState] = useState<BackendConnectionState>("checking");
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);

  const checkReadiness = useCallback(async () => {
    try {
      const data = await apiClient.getReady();
      setReadiness(data);
      setConnectionState(data.status === "ready" ? "ready" : "degraded");
    } catch {
      setReadiness(null);
      setConnectionState("offline");
    }
  }, []);

  useEffect(() => {
    void checkReadiness();
    const intervalId = window.setInterval(() => {
      void checkReadiness();
    }, 30_000);
    return () => window.clearInterval(intervalId);
  }, [checkReadiness]);

  useEffect(() => {
    function handleGlobalKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((prev) => !prev);
      }
    }
    window.addEventListener("keydown", handleGlobalKeyDown);
    return () => window.removeEventListener("keydown", handleGlobalKeyDown);
  }, []);

  return (
    <div className="flex h-screen w-full overflow-hidden bg-[#0B0F17] text-[#F1F5F9]">
      <Sidebar connectionState={connectionState} readiness={readiness} />
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <TopBar
          connectionState={connectionState}
          onOpenCommandPalette={() => setPaletteOpen(true)}
        />
        <main className="flex-1 overflow-y-auto px-6 py-6">{children}</main>
      </div>
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
    </div>
  );
}
