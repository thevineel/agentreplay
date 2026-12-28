import type { ArtifactRef, SpanRecordItem } from "@/lib/types";

export const TRACE_ROW_HEIGHT = 36;
export const MIN_BAR_WIDTH_PCT = 0.8;

export interface SpanNode {
  span: SpanRecordItem;
  depth: number;
  parentId: string | null;
  children: SpanNode[];
  hasError: boolean;
  hasDescendantError: boolean;
  isOrphan: boolean;
}

export interface TraceTreeModel {
  roots: SpanNode[];
  nodesById: Record<string, SpanNode>;
  ancestorIdsBySpanId: Record<string, string[]>;
  traceStartMs: number;
  traceEndMs: number;
  totalDurationMs: number;
  errorSpanIds: string[];
  defaultSelectedSpanId: string | null;
  totalSpanCount: number;
}

export interface FlatSpanRow {
  span: SpanRecordItem;
  spanId: string;
  parentId: string | null;
  depth: number;
  isParent: boolean;
  isCollapsed: boolean;
  isOrphan: boolean;
  hasError: boolean;
  hasDescendantError: boolean;
  offsetMs: number;
  durationMs: number;
  offsetPct: number;
  widthPct: number;
}

export interface VirtualWindow {
  startIndex: number;
  endIndex: number;
  offsetTop: number;
  totalHeight: number;
}

function parseMs(iso: string | null | undefined): number | null {
  if (!iso) {
    return null;
  }
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? null : ms;
}

function resolveSpanDurationMs(span: SpanRecordItem, startMs: number): number {
  const endMs = parseMs(span.ended_at);
  if (endMs !== null && endMs >= startMs) {
    return endMs - startMs;
  }
  if (typeof span.duration_ms === "number" && !Number.isNaN(span.duration_ms) && span.duration_ms >= 0) {
    return span.duration_ms;
  }
  return 0;
}

function compareSpans(a: SpanRecordItem, b: SpanRecordItem): number {
  const aMs = parseMs(a.started_at) ?? 0;
  const bMs = parseMs(b.started_at) ?? 0;
  if (aMs !== bMs) {
    return aMs - bMs;
  }
  return a.span_id.localeCompare(b.span_id);
}

export function buildTraceTree(
  spans: readonly SpanRecordItem[],
  traceStartedAt?: string | null,
  traceEndedAt?: string | null,
): TraceTreeModel {
  if (spans.length === 0) {
    const fallbackStart = parseMs(traceStartedAt) ?? 0;
    const fallbackEnd = parseMs(traceEndedAt) ?? fallbackStart;
    return {
      roots: [],
      nodesById: {},
      ancestorIdsBySpanId: {},
      traceStartMs: fallbackStart,
      traceEndMs: fallbackEnd,
      totalDurationMs: Math.max(0, fallbackEnd - fallbackStart),
      errorSpanIds: [],
      defaultSelectedSpanId: null,
      totalSpanCount: 0,
    };
  }

  const sorted = [...spans].sort(compareSpans);
  const byId = new Map<string, SpanRecordItem>();
  for (const span of sorted) {
    byId.set(span.span_id, span);
  }

  const childrenByParent = new Map<string, SpanRecordItem[]>();
  const rootSpans: Array<{ span: SpanRecordItem; isOrphan: boolean }> = [];

  for (const span of sorted) {
    const parentId = span.parent_span_id;
    if (!parentId) {
      rootSpans.push({ span, isOrphan: false });
      continue;
    }
    if (parentId === span.span_id || !byId.has(parentId)) {
      rootSpans.push({ span, isOrphan: true });
      continue;
    }
    const existing = childrenByParent.get(parentId);
    if (existing) {
      existing.push(span);
    } else {
      childrenByParent.set(parentId, [span]);
    }
  }

  const nodesById: Record<string, SpanNode> = {};
  const ancestorIdsBySpanId: Record<string, string[]> = {};
  const leafErrorSpanIds: string[] = [];
  const wrapperErrorSpanIds: string[] = [];
  const visited = new Set<string>();
  const visiting = new Set<string>();

  function buildNode(
    span: SpanRecordItem,
    depth: number,
    parentId: string | null,
    isOrphan: boolean,
    ancestors: string[],
  ): SpanNode | null {
    if (visiting.has(span.span_id) || visited.has(span.span_id)) {
      return null;
    }
    visiting.add(span.span_id);
    visited.add(span.span_id);

    const hasError = span.status === "error" || span.error !== null;

    ancestorIdsBySpanId[span.span_id] = ancestors;
    const rawChildren = childrenByParent.get(span.span_id) ?? [];
    const childAncestors = [...ancestors, span.span_id];
    const children: SpanNode[] = [];

    for (const childSpan of rawChildren) {
      const childNode = buildNode(
        childSpan,
        depth + 1,
        span.span_id,
        false,
        childAncestors,
      );
      if (childNode) {
        children.push(childNode);
      }
    }

    visiting.delete(span.span_id);

    const hasDescendantError = children.some(
      (child) => child.hasError || child.hasDescendantError,
    );

    if (hasError) {
      if (hasDescendantError) {
        wrapperErrorSpanIds.push(span.span_id);
      } else {
        leafErrorSpanIds.push(span.span_id);
      }
    }

    const node: SpanNode = {
      span,
      depth,
      parentId,
      children,
      hasError,
      hasDescendantError,
      isOrphan,
    };
    nodesById[span.span_id] = node;
    return node;
  }

  const roots: SpanNode[] = [];
  for (const entry of rootSpans) {
    const node = buildNode(entry.span, 0, null, entry.isOrphan, []);
    if (node) {
      roots.push(node);
    }
  }

  // Fallback for disconnected cycles whose members all had parent pointers inside the cycle.
  for (const span of sorted) {
    if (!visited.has(span.span_id)) {
      const node = buildNode(span, 0, null, true, []);
      if (node) {
        roots.push(node);
      }
    }
  }

  let minStartMs = parseMs(traceStartedAt) ?? Number.POSITIVE_INFINITY;
  let maxEndMs = parseMs(traceEndedAt) ?? Number.NEGATIVE_INFINITY;

  for (const span of sorted) {
    const sMs = parseMs(span.started_at);
    if (sMs !== null) {
      if (sMs < minStartMs) {
        minStartMs = sMs;
      }
      const dur = resolveSpanDurationMs(span, sMs);
      const eMs = parseMs(span.ended_at) ?? sMs + dur;
      if (eMs > maxEndMs) {
        maxEndMs = eMs;
      }
    }
  }

  if (!Number.isFinite(minStartMs)) {
    minStartMs = 0;
  }
  if (!Number.isFinite(maxEndMs) || maxEndMs < minStartMs) {
    maxEndMs = minStartMs;
  }

  const totalDurationMs = Math.max(0, maxEndMs - minStartMs);
  const errorSpanIds = [...leafErrorSpanIds, ...wrapperErrorSpanIds];
  const defaultSelectedSpanId =
    errorSpanIds[0] ?? roots[0]?.span.span_id ?? null;

  return {
    roots,
    nodesById,
    ancestorIdsBySpanId,
    traceStartMs: minStartMs,
    traceEndMs: maxEndMs,
    totalDurationMs,
    errorSpanIds,
    defaultSelectedSpanId,
    totalSpanCount: sorted.length,
  };
}

export function projectVisibleRows(
  tree: TraceTreeModel,
  collapsedSpanIds: ReadonlySet<string>,
): FlatSpanRow[] {
  const rows: FlatSpanRow[] = [];
  const scaleMs = tree.totalDurationMs > 0 ? tree.totalDurationMs : 0;

  function walk(node: SpanNode): void {
    const span = node.span;
    const isParent = node.children.length > 0;
    const isCollapsed = isParent && collapsedSpanIds.has(span.span_id);

    const startMs = parseMs(span.started_at) ?? tree.traceStartMs;
    const offsetMs = Math.max(0, startMs - tree.traceStartMs);
    const durationMs = resolveSpanDurationMs(span, startMs);

    const rawOffsetPct = scaleMs > 0 ? (offsetMs / scaleMs) * 100 : 0;
    const offsetPct = Math.min(100 - MIN_BAR_WIDTH_PCT, Math.max(0, rawOffsetPct));
    const rawWidthPct = scaleMs > 0 ? (durationMs / scaleMs) * 100 : 100;
    const widthPct = Math.min(
      100 - offsetPct,
      Math.max(MIN_BAR_WIDTH_PCT, rawWidthPct),
    );

    rows.push({
      span,
      spanId: span.span_id,
      parentId: node.parentId,
      depth: node.depth,
      isParent,
      isCollapsed,
      isOrphan: node.isOrphan,
      hasError: node.hasError,
      hasDescendantError: node.hasDescendantError,
      offsetMs,
      durationMs,
      offsetPct,
      widthPct,
    });

    if (!isCollapsed) {
      for (const child of node.children) {
        walk(child);
      }
    }
  }

  for (const root of tree.roots) {
    walk(root);
  }

  return rows;
}

export function computeVirtualWindow(
  totalCount: number,
  scrollTop: number,
  viewportHeight: number,
  rowHeight: number = TRACE_ROW_HEIGHT,
  overscan: number = 12,
): VirtualWindow {
  if (totalCount <= 0) {
    return {
      startIndex: 0,
      endIndex: 0,
      offsetTop: 0,
      totalHeight: 0,
    };
  }

  const effectiveViewport = Math.max(viewportHeight, rowHeight * 14);
  const rawStart = Math.floor(Math.max(0, scrollTop) / rowHeight) - overscan;
  const startIndex = Math.max(0, rawStart);
  const visibleCount = Math.ceil(effectiveViewport / rowHeight);
  const endIndex = Math.min(totalCount, startIndex + visibleCount + overscan * 2);

  return {
    startIndex,
    endIndex,
    offsetTop: startIndex * rowHeight,
    totalHeight: totalCount * rowHeight,
  };
}

export function collectCollapsibleParentIds(tree: TraceTreeModel): Set<string> {
  const ids = new Set<string>();
  for (const [spanId, node] of Object.entries(tree.nodesById)) {
    if (node.children.length > 0) {
      ids.add(spanId);
    }
  }
  return ids;
}

export function findNextErrorSpanId(
  errorSpanIds: readonly string[],
  currentSpanId: string | null,
): string | null {
  if (errorSpanIds.length === 0) {
    return null;
  }
  if (!currentSpanId) {
    return errorSpanIds[0] ?? null;
  }
  const idx = errorSpanIds.indexOf(currentSpanId);
  if (idx === -1) {
    return errorSpanIds[0] ?? null;
  }
  return errorSpanIds[(idx + 1) % errorSpanIds.length] ?? null;
}

export function isArtifactRef(value: unknown): value is ArtifactRef {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.artifact_id === "string" &&
    typeof candidate.object_key === "string" &&
    typeof candidate.content_type === "string" &&
    typeof candidate.sha256_checksum === "string" &&
    typeof candidate.size_bytes === "number" &&
    typeof candidate.redacted === "boolean"
  );
}
