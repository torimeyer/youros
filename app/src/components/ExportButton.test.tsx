import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  keychainStore: new Map<string, string>(),
}));

vi.mock("@capacitor/core", () => ({
  Capacitor: {
    isNativePlatform: () => capMock.isNativePlatform,
  },
  registerPlugin: (name: string) => {
    if (name === "Keychain") {
      return {
        get: async ({ key }: { key: string }) => ({
          value: capMock.keychainStore.get(key) ?? null,
        }),
        set: async ({ key, value }: { key: string; value: string }) => {
          capMock.keychainStore.set(key, value);
        },
        delete: async ({ key }: { key: string }) => {
          capMock.keychainStore.delete(key);
        },
      };
    }
    return {};
  },
}));

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ExportButton from "./ExportButton";
import { resetNativeAuthForTests, saveNativePairing } from "../lib/serverOrigin";

describe("ExportButton", () => {
  let clickedDownloads: Array<{ href: string; download: string }> = [];
  let originalCreateElement: typeof document.createElement;
  let fetchMock: ReturnType<typeof vi.fn>;
  let createObjectUrlMock: ReturnType<typeof vi.fn>;
  let revokeObjectUrlMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    resetNativeAuthForTests();
    capMock.isNativePlatform = false;
    capMock.keychainStore.clear();
    clickedDownloads = [];
    originalCreateElement = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation(
      ((tag: string) => {
        const el = originalCreateElement(tag) as HTMLAnchorElement;
        if (tag === "a") {
          el.click = () => {
            clickedDownloads.push({ href: el.href, download: el.download });
          };
        }
        return el;
      }) as typeof document.createElement
    );

    createObjectUrlMock = vi.fn(() => "blob:mock-export-url");
    revokeObjectUrlMock = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      value: createObjectUrlMock,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      value: revokeObjectUrlMock,
      configurable: true,
      writable: true,
    });

    fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers(),
      blob: async () => new Blob(["col1,col2\na,b"], { type: "text/csv" }),
    });
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  afterEach(() => {
    resetNativeAuthForTests();
    capMock.isNativePlatform = false;
    capMock.keychainStore.clear();
    Reflect.deleteProperty(navigator, "share");
    Reflect.deleteProperty(navigator, "canShare");
    vi.restoreAllMocks();
  });

  it("renders the export button", () => {
    render(<ExportButton buildUrl={(f) => `/api/export/tasks?format=${f}`} />);
    expect(screen.getByTestId("export-button")).toBeInTheDocument();
  });

  it("shows the Download label in the button", () => {
    render(<ExportButton buildUrl={(f) => `/api/export/tasks?format=${f}`} />);
    expect(screen.getByText("Download")).toBeInTheDocument();
  });

  it("opens the dropdown menu on click", () => {
    render(<ExportButton buildUrl={(f) => `/api/export/tasks?format=${f}`} />);
    expect(screen.queryByTestId("export-menu")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("export-button"));
    expect(screen.getByTestId("export-menu")).toBeInTheDocument();
    expect(screen.getByText("As Markdown")).toBeInTheDocument();
    expect(screen.getByText("As CSV")).toBeInTheDocument();
  });

  it("fetches via apiFetch and triggers a Blob download with the correct URL when a format is picked", async () => {
    render(
      <ExportButton
        contentLabel="tasks"
        buildUrl={(f) => `/api/export/tasks?format=${f}&status=open`}
      />
    );
    fireEvent.click(screen.getByTestId("export-button"));
    fireEvent.click(screen.getByTestId("export-option-csv"));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/export/tasks?format=csv&status=open",
        expect.objectContaining({ method: "GET" })
      );
      expect(clickedDownloads).toHaveLength(1);
    });
    expect(clickedDownloads[0].href).toBe("blob:mock-export-url");
    expect(clickedDownloads[0].download).toBe("tasks.csv");
    expect(revokeObjectUrlMock).toHaveBeenCalledWith("blob:mock-export-url");
  });

  it("shows a confirmation message after triggering a download", async () => {
    render(
      <ExportButton
        contentLabel="tasks"
        buildUrl={(f) => `/api/export/tasks?format=${f}`}
      />
    );
    fireEvent.click(screen.getByTestId("export-button"));
    fireEvent.click(screen.getByTestId("export-option-markdown"));
    await waitFor(() => {
      expect(screen.getByTestId("export-confirmation")).toHaveTextContent(
        "Downloaded tasks.md"
      );
    });
  });

  it("only renders the formats requested via props", () => {
    render(
      <ExportButton
        contentLabel="timeline"
        formats={["markdown"]}
        buildUrl={(f) => `/api/export/timeline?format=${f}`}
      />
    );
    fireEvent.click(screen.getByTestId("export-button"));
    expect(screen.getByText("As Markdown")).toBeInTheDocument();
    expect(screen.queryByText("As CSV")).not.toBeInTheDocument();
  });

  it("trigger button has w-full so it aligns with sibling rows in a dropdown", () => {
    render(<ExportButton buildUrl={(f) => `/api/export/tasks?format=${f}`} />);
    expect(screen.getByTestId("export-button")).toHaveClass("w-full");
  });

  it("renders a bordered toolbar button with w-auto wrapper when variant is button", async () => {
    render(
      <ExportButton
        variant="button"
        contentLabel="usage-report"
        buildUrl={(f) => `/api/export/usage?format=${f}`}
      />
    );
    const btn = screen.getByTestId("export-button");
    expect(btn).toHaveClass("inline-flex");
    expect(btn).toHaveClass("min-h-[44px]");
    expect(btn).toHaveClass("rounded-lg");
    expect(btn).not.toHaveClass("w-full");
    expect(btn.parentElement).toHaveClass("w-auto");
    expect(btn.parentElement).not.toHaveClass("w-full");

    fireEvent.click(btn);
    fireEvent.click(screen.getByTestId("export-option-csv"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/export/usage?format=csv",
        expect.objectContaining({ method: "GET" })
      );
      expect(clickedDownloads).toHaveLength(1);
    });
  });

  it("uses readable light-mode and dark-mode contrast classes on export confirmation", async () => {
    render(
      <ExportButton
        variant="button"
        contentLabel="usage-report"
        buildUrl={(f) => `/api/export/usage?format=${f}`}
      />
    );
    fireEvent.click(screen.getByTestId("export-button"));
    fireEvent.click(screen.getByTestId("export-option-csv"));
    const toast = await screen.findByTestId("export-confirmation");
    expect(toast).toHaveClass("text-emerald-800");
    expect(toast).toHaveClass("dark:text-emerald-300");
    expect(toast).toHaveClass("bg-emerald-500/15");
  });

  it("fetches with Bearer auth and uses navigator.share on native iOS", async () => {
    capMock.isNativePlatform = true;
    await saveNativePairing("https://mac-a.tail123.ts.net", "tok-export-1");

    const shareMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "share", {
      value: shareMock,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(navigator, "canShare", {
      value: vi.fn(() => true),
      configurable: true,
      writable: true,
    });

    render(
      <ExportButton
        contentLabel="timeline"
        formats={["markdown"]}
        buildUrl={(f) => `/api/export/timeline?format=${f}&days=30`}
      />
    );
    fireEvent.click(screen.getByTestId("export-button"));
    fireEvent.click(screen.getByTestId("export-option-markdown"));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "https://mac-a.tail123.ts.net/api/export/timeline?format=markdown&days=30",
        expect.objectContaining({
          credentials: "omit",
          redirect: "error",
          headers: expect.objectContaining({
            Authorization: "Bearer tok-export-1",
          }),
        })
      );
      expect(shareMock).toHaveBeenCalledTimes(1);
    });
    expect(clickedDownloads).toHaveLength(0);
    expect(screen.getByTestId("export-confirmation")).toHaveTextContent(
      "Shared timeline.md"
    );
  });
});
