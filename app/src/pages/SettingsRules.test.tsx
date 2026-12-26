import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SettingsRules from "./SettingsRules";
import GuardrailsPanel from "../components/GuardrailsPanel";

// Mock the api client.
vi.mock("../lib/api", () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

// matchMedia is required by TopBar.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
});

import { api } from "../lib/api";

const mockedGet = vi.mocked(api.get);
const mockedPut = vi.mocked(api.put);
const mockedPost = vi.mocked(api.post);

const customOnlyRules = [
  {
    key: "saa_must_spawn",
    enabled: false,
    params: {
      trigger_words: ["saa", "diagnose", "fix"],
    },
    meta: {
      title: "Spawn agents for fix and diagnose requests",
      description:
        "When a message starts with a trigger word, route work to a background agent instead of inline edits.",
      category: "agent_flow",
      params: {
        trigger_words: {
          type: "list[str]",
          label: "Trigger words",
          help: "Message prefixes that require an Agent call.",
        },
      },
    },
    default_enabled: false,
    source: "default",
  },
  {
    key: "task_hygiene",
    enabled: true,
    params: {
      min_title_length: 5,
    },
    meta: {
      title: "Block garbage-titled tasks",
      description: "Stops vague task titles from being created.",
      category: "quality",
      params: {
        min_title_length: {
          type: "int",
          label: "Minimum title length",
          help: "Titles shorter than this are blocked.",
        },
      },
    },
    default_enabled: true,
    source: "default",
  },
];

const mixedRules = [
  {
    key: "incremental_commit_warning",
    enabled: true,
    params: { max_uncommitted_files: 5 },
    meta: {
      title: "Warn when too many uncommitted files pile up",
      description:
        "Reminds you to commit your work before stacking too many unsaved file changes.",
      category: "quality",
      params: {
        max_uncommitted_files: {
          type: "int",
          label: "Uncommitted file threshold",
          help: "Number of uncommitted files that triggers the reminder.",
        },
      },
    },
    default_enabled: true,
    source: "default",
  },
  {
    key: "bash_guards",
    enabled: true,
    params: { require_curl_timeout: true },
    meta: {
      title: "Block risky shell commands",
      description:
        "Prevents hanging network calls without timeouts, accidental dev-server starts, and unlabeled git stashes.",
      category: "tool_guards",
      params: {
        require_curl_timeout: {
          type: "bool",
          label: "Require --connect-timeout on curl",
          help: "Blocks curl commands that omit --connect-timeout.",
        },
      },
    },
    default_enabled: true,
    source: "default",
  },
  {
    key: "home_scan_guard",
    enabled: true,
    params: {},
    meta: {
      title: "Protect personal Mac folders",
      description:
        "Stops agents from scanning your home folder, Desktop, Documents, Downloads, or iCloud Drive.",
      category: "tool_guards",
      params: {},
    },
    default_enabled: true,
    source: "default",
  },
  ...customOnlyRules,
];

function renderPage() {
  return render(
    <MemoryRouter>
      <SettingsRules />
    </MemoryRouter>,
  );
}

describe("SettingsRules", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedGet.mockResolvedValue(structuredClone(customOnlyRules));
    mockedPut.mockResolvedValue(structuredClone(customOnlyRules[0]));
    mockedPost.mockResolvedValue({});
  });

  it("renders a Back to Settings link and Agent Guardrails heading", async () => {
    renderPage();
    const backLink = screen.getByTestId("back-to-settings-link");
    expect(backLink).toHaveAttribute("href", "/settings");
    expect(backLink).toHaveTextContent("← Back to Settings");
    expect(
      screen.getByRole("heading", { name: "Agent Guardrails" }),
    ).toBeInTheDocument();
  });

  it("renders all rules directly when no everyday guardrail keys are present", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-card-saa_must_spawn"),
      ).toBeInTheDocument();
    });
    expect(screen.getByTestId("rule-card-task_hygiene")).toBeInTheDocument();
    expect(
      screen.queryByTestId("advanced-rules-toggle"),
    ).not.toBeInTheDocument();
  });

  it("splits everyday guardrails from collapsed Advanced hook rules accordion", async () => {
    mockedGet.mockResolvedValueOnce(structuredClone(mixedRules));
    renderPage();

    await waitFor(() => {
      expect(screen.getByTestId("rule-card-bash_guards")).toBeInTheDocument();
    });

    // Everyday guardrails render in curated order (bash_guards, home_scan_guard, incremental_commit_warning).
    const primaryList = screen.getByTestId("primary-rules-list");
    const rowIds = Array.from(
      primaryList.querySelectorAll('[data-testid^="rule-card-"]'),
    ).map((el) => el.getAttribute("data-testid"));
    expect(rowIds).toEqual([
      "rule-card-bash_guards",
      "rule-card-home_scan_guard",
      "rule-card-incremental_commit_warning",
    ]);

    // Advanced hook rules are collapsed by default.
    const advToggle = screen.getByTestId("advanced-rules-toggle");
    expect(advToggle).toHaveAttribute("aria-expanded", "false");
    expect(advToggle).toHaveTextContent("Advanced hook rules (2)");
    expect(
      screen.queryByTestId("rule-card-saa_must_spawn"),
    ).not.toBeInTheDocument();

    // Expanding the accordion shows the remaining rules.
    fireEvent.click(advToggle);
    expect(advToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("rule-card-saa_must_spawn")).toBeInTheDocument();
    expect(screen.getByTestId("rule-card-task_hygiene")).toBeInTheDocument();
  });

  it("keeps parameter inputs collapsed until Customize is clicked", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-card-saa_must_spawn"),
      ).toBeInTheDocument();
    });

    expect(
      screen.queryByTestId("rule-saa_must_spawn-param-trigger_words"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("rule-reset-saa_must_spawn"),
    ).not.toBeInTheDocument();

    const customizeBtn = screen.getByTestId("rule-customize-saa_must_spawn");
    expect(customizeBtn).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(customizeBtn);
    expect(customizeBtn).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByTestId("rule-saa_must_spawn-param-trigger_words"),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId("rule-reset-saa_must_spawn"),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId("rule-activity-link-saa_must_spawn"),
    ).toBeInTheDocument();
  });

  it("toggles a rule's enabled state and PUTs with optimistic update", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-toggle-saa_must_spawn"),
      ).toBeInTheDocument();
    });
    const toggle = screen.getByTestId("rule-toggle-saa_must_spawn");
    expect(toggle).toHaveAttribute("aria-checked", "false");

    mockedPut.mockResolvedValueOnce({
      ...customOnlyRules[0],
      enabled: true,
      source: "user",
    });

    fireEvent.click(toggle);

    // Optimistic update flips the UI immediately.
    expect(toggle).toHaveAttribute("aria-checked", "true");

    await waitFor(() => {
      expect(mockedPut).toHaveBeenCalledWith("/rules/saa_must_spawn", {
        enabled: true,
      });
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-success")).toBeInTheDocument();
    });
  });

  it("rolls back optimistic update and shows error toast on PUT failure", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-toggle-saa_must_spawn"),
      ).toBeInTheDocument();
    });
    const toggle = screen.getByTestId("rule-toggle-saa_must_spawn");

    mockedPut.mockRejectedValueOnce(new Error("boom"));

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-checked", "true");

    await waitFor(() => {
      expect(toggle).toHaveAttribute("aria-checked", "false");
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-error")).toBeInTheDocument();
    });
  });

  it("commits a list[str] param on blur with the parsed array", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-customize-saa_must_spawn"),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("rule-customize-saa_must_spawn"));

    const input = screen.getByTestId(
      "rule-saa_must_spawn-param-trigger_words",
    ) as HTMLInputElement;
    expect(input.value).toBe("saa, diagnose, fix");

    fireEvent.change(input, { target: { value: "saa, fix, debug" } });
    fireEvent.blur(input);

    await waitFor(() => {
      expect(mockedPut).toHaveBeenCalledWith("/rules/saa_must_spawn", {
        params: { trigger_words: ["saa", "fix", "debug"] },
      });
    });
  });

  it("does not PUT when the param value is unchanged on blur", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-customize-saa_must_spawn"),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("rule-customize-saa_must_spawn"));

    const input = screen.getByTestId(
      "rule-saa_must_spawn-param-trigger_words",
    ) as HTMLInputElement;
    fireEvent.focus(input);
    fireEvent.blur(input);
    expect(mockedPut).not.toHaveBeenCalled();
  });

  it("resets a single rule to default and refreshes the list", async () => {
    renderPage();
    await waitFor(() => {
      expect(
        screen.getByTestId("rule-customize-saa_must_spawn"),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("rule-customize-saa_must_spawn"));

    mockedPost.mockResolvedValueOnce({});
    mockedGet.mockResolvedValueOnce(structuredClone(customOnlyRules));

    fireEvent.click(screen.getByTestId("rule-reset-saa_must_spawn"));

    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith("/rules/reset", {
        key: "saa_must_spawn",
      });
    });
    await waitFor(() => {
      expect(mockedGet).toHaveBeenCalledTimes(2);
    });
  });

  it("reset-all asks for confirmation and POSTs an empty body", async () => {
    renderPage();
    await waitFor(() => {
      expect(screen.getByTestId("reset-all-rules")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("reset-all-rules"));
    expect(screen.getByText("Reset all rules?")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("confirm-modal-confirm"));
    await waitFor(() => {
      expect(mockedPost).toHaveBeenCalledWith("/rules/reset", {});
    });
  });

  it("shows Customized badge with accessible contrast only for user-overridden rules", async () => {
    const overridden = structuredClone(customOnlyRules);
    overridden[0].source = "user";
    overridden[0].enabled = true;
    mockedGet.mockResolvedValueOnce(overridden);
    renderPage();

    await waitFor(() => {
      expect(
        screen.getByTestId("rule-source-saa_must_spawn"),
      ).toHaveTextContent("Customized");
    });

    const badge = screen.getByTestId("rule-source-saa_must_spawn");
    expect(badge.className).toContain("bg-blue-50");
    expect(badge.className).toContain("text-blue-700");

    // Default rules do not render the Customized badge.
    expect(
      screen.queryByTestId("rule-source-task_hygiene"),
    ).not.toBeInTheDocument();
  });

  it("accepts wrapped { rules: [...] } responses from GET /rules", async () => {
    mockedGet.mockResolvedValueOnce({ rules: structuredClone(mixedRules) });
    renderPage();
    await waitFor(() => {
      expect(screen.getByTestId("rule-card-bash_guards")).toBeInTheDocument();
    });
  });

  it("surfaces a load error when GET fails", async () => {
    mockedGet.mockRejectedValueOnce(new Error("nope"));
    renderPage();
    await waitFor(() => {
      expect(screen.getByTestId("rules-load-error")).toBeInTheDocument();
    });
  });

  it("renders compact embedded header inside Settings when embedded prop is true", async () => {
    mockedGet.mockResolvedValueOnce(structuredClone(mixedRules));
    render(
      <MemoryRouter>
        <GuardrailsPanel embedded />
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("rule-card-bash_guards")).toBeInTheDocument();
    });
    expect(
      screen.getByRole("heading", { name: "Agent Guardrails" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Safety defaults your agents follow automatically."),
    ).toBeInTheDocument();
    expect(screen.getByTestId("reset-all-rules")).toBeInTheDocument();
  });
});
