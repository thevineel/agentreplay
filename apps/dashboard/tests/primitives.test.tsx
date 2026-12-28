import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MonoId, truncateUuid } from "@/components/ui/MonoId";
import { SpanKindBadge } from "@/components/ui/SpanKindBadge";
import { StatusBadge } from "@/components/ui/StatusBadge";

describe("UI Primitives", () => {
  it("renders all ExecutionStatus variants in StatusBadge", () => {
    const statuses = ["ok", "error", "unset", "cancelled"] as const;
    render(
      <div>
        {statuses.map((s) => (
          <StatusBadge key={s} status={s} />
        ))}
      </div>,
    );

    for (const status of statuses) {
      const el = screen.getByText(status).closest("[data-status]");
      expect(el).toHaveAttribute("data-status", status);
    }
  });

  it("renders all OpenInference SpanKind variants in SpanKindBadge", () => {
    const kinds = ["agent", "llm", "tool", "retriever", "embedding", "chain"] as const;
    render(
      <div>
        {kinds.map((k) => (
          <SpanKindBadge key={k} kind={k} />
        ))}
      </div>,
    );

    for (const kind of kinds) {
      const el = screen.getByText(kind).closest("[data-span-kind]");
      expect(el).toHaveAttribute("data-span-kind", kind);
    }
  });

  it("truncates UUIDs and copies full ID to clipboard with visual feedback", async () => {
    const fullId = "01940f2a-3333-7000-8000-000000000003";
    expect(truncateUuid(fullId)).toBe("01940f2a…0003");

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    render(<MonoId id={fullId} />);

    expect(screen.getByText("01940f2a…0003")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: `Copy ID ${fullId}` });
    fireEvent.click(button);

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(fullId);
      expect(screen.getByRole("status")).toHaveTextContent("Copied!");
    });
  });
});
