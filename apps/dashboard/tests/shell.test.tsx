import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppShell } from "@/components/layout/AppShell";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { Sidebar } from "@/components/layout/Sidebar";

const pushMock = vi.fn();
let mockPathname = "/";

vi.mock("next/navigation", () => ({
  usePathname: () => mockPathname,
  useRouter: () => ({
    push: pushMock,
  }),
}));

describe("Navigation Shell & CommandPalette", () => {
  beforeEach(() => {
    pushMock.mockReset();
    mockPathname = "/";
  });

  it("renders all 8 routes in Sidebar and highlights the active route", () => {
    mockPathname = "/traces";
    render(
      <Sidebar
        connectionState="ready"
        readiness={{
          status: "ready",
          checks: { postgres: "ok", redis: "ok", s3: "ok" },
        }}
      />,
    );

    expect(screen.getByText("AGENTREPLAY")).toBeInTheDocument();
    expect(screen.getByText("Local workspace")).toBeInTheDocument();
    expect(screen.getByText("Backend Ready")).toBeInTheDocument();

    const expectedLabels = [
      "Overview",
      "Traces",
      "Replay Studio",
      "Comparisons",
      "Evaluations",
      "Datasets",
      "Analytics",
      "Settings",
    ];
    for (const label of expectedLabels) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }

    const tracesLink = screen.getByRole("link", { name: /Traces/i });
    expect(tracesLink).toHaveAttribute("aria-current", "page");

    const overviewLink = screen.getByRole("link", { name: /Overview/i });
    expect(overviewLink).not.toHaveAttribute("aria-current", "page");
  });

  it("opens CommandPalette on Cmd/Ctrl+K, filters routes, and supports trace UUID jumps", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            status: "ready",
            checks: { postgres: "ok", redis: "ok", s3: "ok" },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    render(
      <AppShell>
        <div>Shell Body</div>
      </AppShell>,
    );

    expect(screen.queryByRole("dialog", { name: "Command Palette" })).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });

    const dialog = await screen.findByRole("dialog", { name: "Command Palette" });
    expect(dialog).toBeInTheDocument();

    const input = within(dialog).getByLabelText("Command palette search");
    fireEvent.change(input, { target: { value: "Replay" } });
    expect(within(dialog).getByText("Replay Studio")).toBeInTheDocument();
    expect(within(dialog).queryByText("Datasets")).not.toBeInTheDocument();

    const traceId = "01940f2a-3333-7000-8000-000000000003";
    fireEvent.change(input, { target: { value: traceId } });
    const jumpBtn = within(dialog).getByText(`Jump to Trace ${traceId}`);
    expect(jumpBtn).toBeInTheDocument();

    fireEvent.click(jumpBtn);
    await waitFor(() => {
      expect(pushMock).toHaveBeenCalledWith(`/traces/${traceId}`);
    });
  });

  it("closes CommandPalette on Escape", () => {
    const onClose = vi.fn();
    render(<CommandPalette open onClose={onClose} />);
    const dialog = screen.getByRole("dialog", { name: "Command Palette" });
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
