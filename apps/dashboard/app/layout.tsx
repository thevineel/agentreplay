import type { Metadata } from "next";
import type { ReactNode } from "react";
import { AppShell } from "@/components/layout/AppShell";
import "./globals.css";

export const metadata: Metadata = {
  title: "AgentReplay — AI-Agent Observability & Deterministic Replay",
  description:
    "Open-source observability, trace inspection, and deterministic replay platform for AI agents.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="bg-[#0B0F17] text-[#F1F5F9] antialiased">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
