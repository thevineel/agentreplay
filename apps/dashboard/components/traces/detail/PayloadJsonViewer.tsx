"use client";

import { useEffect, useState } from "react";
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  Eye,
  HardDrive,
  ShieldCheck,
} from "lucide-react";
import { MonoId } from "@/components/ui/MonoId";
import { apiClient } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { isArtifactRef } from "@/lib/trace-tree";

interface PayloadJsonViewerProps {
  label?: string;
  value: unknown;
  traceId: string;
  artifactCache: Record<string, unknown>;
  onCacheArtifact: (artifactId: string, content: unknown) => void;
  defaultExpanded?: boolean;
}

export function PayloadJsonViewer({
  label,
  value,
  traceId,
  artifactCache,
  onCacheArtifact,
  defaultExpanded = true,
}: PayloadJsonViewerProps) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [copied, setCopied] = useState(false);
  const [loadingArtifact, setLoadingArtifact] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [artifactError, setArtifactError] = useState<string | null>(null);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 1800);
    return () => window.clearTimeout(timer);
  }, [copied]);

  if (value === null || value === undefined) {
    return (
      <div className="rounded-md border border-[#243047] bg-[#0B0F17] px-3 py-2.5">
        {label ? (
          <div className="mb-1 text-[11px] font-medium uppercase tracking-wider text-[#64748B]">
            {label}
          </div>
        ) : null}
        <span className="font-mono-tabular text-xs text-[#64748B]">null (not recorded)</span>
      </div>
    );
  }

  if (isArtifactRef(value)) {
    const hasLoaded = Object.prototype.hasOwnProperty.call(
      artifactCache,
      value.artifact_id,
    );
    const loadedValue = hasLoaded ? artifactCache[value.artifact_id] : undefined;

    async function handleLoadPreview() {
      if (loadingArtifact || !isArtifactRef(value)) return;
      setLoadingArtifact(true);
      setArtifactError(null);
      try {
        const content = await apiClient.getArtifactContent(
          traceId,
          value.artifact_id,
        );
        onCacheArtifact(value.artifact_id, content);
      } catch (err) {
        setArtifactError(
          err instanceof Error
            ? err.message
            : "Failed to load offloaded artifact from MinIO.",
        );
      } finally {
        setLoadingArtifact(false);
      }
    }

    async function handleDownloadArtifact() {
      if (downloading || !isArtifactRef(value)) return;
      setDownloading(true);
      setArtifactError(null);
      try {
        const content = hasLoaded
          ? loadedValue
          : await apiClient.getArtifactContent(traceId, value.artifact_id);
        if (!hasLoaded) {
          onCacheArtifact(value.artifact_id, content);
        }
        const serialized =
          typeof content === "string"
            ? content
            : JSON.stringify(content, null, 2);
        const blob = new Blob([serialized], { type: value.content_type });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = `artifact-${value.artifact_id}.json`;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
      } catch (err) {
        setArtifactError(
          err instanceof Error
            ? err.message
            : "Failed to download offloaded artifact.",
        );
      } finally {
        setDownloading(false);
      }
    }

    return (
      <div
        data-testid={`artifact-ref-card-${value.artifact_id}`}
        className="space-y-2.5 rounded-md border border-[#00D9FF]/35 bg-[#0B0F17] p-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <HardDrive className="h-4 w-4 text-[#00D9FF]" aria-hidden="true" />
            <span className="text-xs font-semibold text-[#F1F5F9]">
              {label ? `${label} · Offloaded Artifact` : "Offloaded Artifact"}
            </span>
            <span className="font-mono-tabular rounded border border-[#243047] bg-[#161F30] px-1.5 py-0.5 text-[10px] text-[#00D9FF]">
              {formatBytes(value.size_bytes)}
            </span>
            {value.redacted ? (
              <span className="font-mono-tabular inline-flex items-center gap-1 rounded border border-[#10B981]/35 bg-[#10B981]/10 px-1.5 py-0.5 text-[10px] text-[#10B981]">
                <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                <span>Redacted</span>
              </span>
            ) : null}
          </div>

          <div className="flex items-center gap-1.5">
            {!hasLoaded ? (
              <button
                type="button"
                onClick={() => void handleLoadPreview()}
                disabled={loadingArtifact}
                className="inline-flex items-center gap-1.5 rounded border border-[#00D9FF]/45 bg-[#00D9FF]/15 px-2.5 py-1 text-xs font-medium text-[#00D9FF] transition-colors hover:bg-[#00D9FF]/25 disabled:opacity-60"
              >
                <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{loadingArtifact ? "Loading..." : "Load Preview"}</span>
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => void handleDownloadArtifact()}
              disabled={downloading}
              className="inline-flex items-center gap-1.5 rounded border border-[#243047] bg-[#161F30] px-2.5 py-1 text-xs font-medium text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9] disabled:opacity-60"
            >
              <Download className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
              <span>{downloading ? "Downloading..." : "Download"}</span>
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-1.5 text-[11px] text-[#94A3B8] sm:grid-cols-2">
          <div className="flex items-center gap-1.5">
            <span className="text-[#64748B]">Artifact:</span>
            <MonoId id={value.artifact_id} />
          </div>
          <div className="flex items-center gap-1.5">
            <span className="text-[#64748B]">SHA-256:</span>
            <MonoId id={value.sha256_checksum} prefixLength={10} suffixLength={6} />
          </div>
        </div>

        <div
          title={value.object_key}
          className="font-mono-tabular truncate text-[11px] text-[#64748B]"
        >
          s3://{value.object_key}
        </div>

        {artifactError ? (
          <div
            role="alert"
            className="flex items-center gap-2 rounded border border-[#EF4444]/45 bg-[#2A1218] px-2.5 py-1.5 text-xs text-[#FCA5A5]"
          >
            <AlertCircle className="h-3.5 w-3.5 shrink-0 text-[#EF4444]" aria-hidden="true" />
            <span>{artifactError}</span>
          </div>
        ) : null}

        {hasLoaded ? (
          <PayloadJsonViewer
            value={loadedValue}
            traceId={traceId}
            artifactCache={artifactCache}
            onCacheArtifact={onCacheArtifact}
          />
        ) : null}
      </div>
    );
  }

  const formattedJson =
    typeof value === "string" ? value : JSON.stringify(value, null, 2);

  async function handleCopyJson() {
    try {
      await navigator.clipboard.writeText(formattedJson);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="rounded-md border border-[#243047] bg-[#0B0F17]">
      <div className="flex items-center justify-between gap-2 border-b border-[#243047]/80 px-3 py-1.5">
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="inline-flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-[#94A3B8] hover:text-[#F1F5F9]"
        >
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5 text-[#00D9FF]" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-[#64748B]" aria-hidden="true" />
          )}
          <span>{label ?? "JSON Payload"}</span>
        </button>

        <button
          type="button"
          onClick={() => void handleCopyJson()}
          aria-label={label ? `Copy ${label}` : "Copy JSON"}
          className="inline-flex items-center gap-1 rounded border border-[#243047] bg-[#161F30] px-2 py-0.5 text-[11px] text-[#CBD5E1] transition-colors hover:border-[#00D9FF]/50 hover:text-[#F1F5F9]"
        >
          {copied ? (
            <>
              <Check className="h-3 w-3 text-[#10B981]" aria-hidden="true" />
              <span className="text-[#10B981]">Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3 w-3 text-[#64748B]" aria-hidden="true" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>

      {expanded ? (
        <pre className="font-mono-tabular max-h-80 overflow-auto p-3 text-xs leading-relaxed text-[#E2E8F0]">
          <code>{formattedJson}</code>
        </pre>
      ) : null}
    </div>
  );
}
