import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, fireEvent } from "@testing-library/react";
import App from "./App";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("NAS dashboard", () => {
  it("shows discovered drive details", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ drives: [{
        name: "sdb1", path: "/dev/sdb1", size_bytes: 1000000000,
        filesystem: "ntfs", label: "Test USB", uuid: "uuid-1",
        mountpoints: [], transport: "usb", removable: true,
        read_only: false, model: "Ultra", serial: "abc", status: "unmounted",
      }] }),
    }));
    render(<App />);
    expect(await screen.findByText("Test USB")).toBeInTheDocument();
    expect(screen.getByText("ntfs")).toBeInTheDocument();
    expect(screen.getByText("Not mounted")).toBeInTheDocument();
  });

  it("marks protected storage clearly", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ drives: [{
        name: "sda1", path: "/dev/sda1", size_bytes: 1000000000000,
        filesystem: "ntfs", label: "SG Jaspio Family", uuid: "existing-data-uuid",
        mountpoints: ["/mnt/homelab-drive"], transport: "usb", removable: true,
        read_only: false, model: "Seagate", serial: "existing", status: "protected",
      }] }),
    }));
    render(<App />);
    expect(await screen.findByText("SG Jaspio Family")).toBeInTheDocument();
    expect(screen.getByText("Protected volume")).toBeInTheDocument();
  });

  it("shows empty state when no partitions are found", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ drives: [] }) }));
    render(<App />);
    expect(await screen.findByText("No partitions found")).toBeInTheDocument();
  });

  it("shows a helpful message when the API fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't connect to the NAS service");
  });

  it("refreshes the inventory when requested", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ drives: [] }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    await screen.findByText("No partitions found");
    fireEvent.click(screen.getByRole("button", { name: /refresh/i }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
