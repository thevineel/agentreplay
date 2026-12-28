"use client";

import { useState, type FormEvent } from "react";
import { Check, KeyRound, Shield } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import {
  getLocalWorkspaceApiKey,
  setLocalWorkspaceApiKey,
} from "@/lib/api";

export default function SettingsPage() {
  const [apiKeyInput, setApiKeyInput] = useState<string>(() => getLocalWorkspaceApiKey() ?? "");
  const [saved, setSaved] = useState(false);

  function handleSave(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setLocalWorkspaceApiKey(apiKeyInput);
    setSaved(true);
    window.setTimeout(() => setSaved(false), 2000);
  }

  function handleClear() {
    setApiKeyInput("");
    setLocalWorkspaceApiKey(null);
    setSaved(false);
  }

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>Local Workspace Proxy &amp; API Key Override</CardTitle>
          <CardDescription>
            Server-side <code className="font-mono-tabular text-[#00D9FF]">AGENTREPLAY_API_KEY</code>{" "}
            from <code className="font-mono-tabular">.env.local</code> is preferred. Use this session
            override only for temporary local workspace switching.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSave} className="space-y-4">
            <div>
              <label
                htmlFor="local-api-key"
                className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-[#CBD5E1]"
              >
                <KeyRound className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
                <span>Session API Key Override</span>
              </label>
              <input
                id="local-api-key"
                type="password"
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                placeholder="ar_local_... (optional; stored only in browser sessionStorage)"
                className="font-mono-tabular w-full rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-2 text-xs text-[#F1F5F9] placeholder-[#64748B] focus:border-[#00D9FF] focus:outline-none"
              />
            </div>

            <div className="flex items-center gap-3">
              <button
                type="submit"
                className="inline-flex items-center gap-1.5 rounded-md border border-[#00D9FF]/45 bg-[#00D9FF]/15 px-3.5 py-1.5 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/25"
              >
                {saved ? <Check className="h-3.5 w-3.5" aria-hidden="true" /> : null}
                <span>{saved ? "Saved to session" : "Save override"}</span>
              </button>
              <button
                type="button"
                onClick={handleClear}
                className="rounded-md border border-[#243047] bg-[#161F30] px-3 py-1.5 text-xs text-[#94A3B8] transition-colors hover:bg-[#1C273D] hover:text-[#F1F5F9]"
              >
                Clear override
              </button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Proxy &amp; Retention Architecture</CardTitle>
          <CardDescription>Default local-first endpoints and security rules.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-xs text-[#CBD5E1]">
          <div className="flex items-center justify-between rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-2">
            <span className="text-[#94A3B8]">Next.js Proxy Endpoint</span>
            <span className="font-mono-tabular text-[#00D9FF]">/api/agentreplay/[...path]</span>
          </div>
          <div className="flex items-center justify-between rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-2">
            <span className="text-[#94A3B8]">Default Upstream API URL</span>
            <span className="font-mono-tabular text-[#F1F5F9]">http://localhost:8000</span>
          </div>
          <div className="flex items-start gap-2 rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-2.5 text-[#94A3B8]">
            <Shield className="mt-0.5 h-4 w-4 shrink-0 text-[#10B981]" aria-hidden="true" />
            <span>
              Raw API keys are never persisted by PostgreSQL (SHA-256 hash only) and never exposed
              to client JavaScript bundles.
            </span>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
