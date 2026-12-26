import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import TimeFilter from "./TimeFilter";

describe("TimeFilter", () => {
  it("renders 3 pills by default with updated plain-English labels", () => {
    render(<TimeFilter value="week" onChange={vi.fn()} />);
    expect(screen.getByTestId("time-filter-today")).toBeInTheDocument();
    expect(screen.getByTestId("time-filter-week")).toBeInTheDocument();
    expect(screen.getByTestId("time-filter-month")).toBeInTheDocument();
    expect(screen.queryByTestId("time-filter-all")).not.toBeInTheDocument();
    expect(screen.getByText("Today")).toBeInTheDocument();
    expect(screen.getByText("Last 7 days")).toBeInTheDocument();
    expect(screen.getByText("Last 30 days")).toBeInTheDocument();
  });

  it("places 'All time' last when includeAll is true", () => {
    render(<TimeFilter value="today" onChange={vi.fn()} includeAll />);
    const radios = screen.getAllByRole("radio");
    expect(radios).toHaveLength(4);
    expect(radios.map((r) => r.getAttribute("data-period"))).toEqual([
      "today",
      "week",
      "month",
      "all",
    ]);
    expect(radios[3]).toHaveTextContent("All time");
  });

  it("applies flex-wrap on container and 44px minimum height on pills", () => {
    render(<TimeFilter value="today" onChange={vi.fn()} includeAll />);
    const group = screen.getByRole("radiogroup");
    expect(group.className).toContain("flex-wrap");
    for (const pill of screen.getAllByRole("radio")) {
      expect(pill.className).toContain("min-h-[44px]");
      expect(pill.className).toContain("whitespace-nowrap");
    }
  });

  it("marks the active pill with aria-checked=true and tabIndex=0", () => {
    render(<TimeFilter value="month" onChange={vi.fn()} />);
    expect(screen.getByTestId("time-filter-month")).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("time-filter-month")).toHaveAttribute("tabIndex", "0");
    expect(screen.getByTestId("time-filter-week")).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("time-filter-week")).toHaveAttribute("tabIndex", "-1");
  });

  it("gives the first pill tabIndex=0 when value is not in effectiveOrder so focus is never trapped", () => {
    render(<TimeFilter value="all" onChange={vi.fn()} />);
    expect(screen.getByTestId("time-filter-today")).toHaveAttribute("tabIndex", "0");
    expect(screen.getByTestId("time-filter-week")).toHaveAttribute("tabIndex", "-1");
    expect(screen.getByTestId("time-filter-month")).toHaveAttribute("tabIndex", "-1");
  });

  it("calls onChange with the correct value when a pill is clicked", () => {
    const handler = vi.fn();
    render(<TimeFilter value="week" onChange={handler} />);
    fireEvent.click(screen.getByTestId("time-filter-today"));
    expect(handler).toHaveBeenCalledWith("today");
  });

  it("calls onChange when Enter is pressed on a focused pill", () => {
    const handler = vi.fn();
    render(<TimeFilter value="week" onChange={handler} />);
    const pill = screen.getByTestId("time-filter-month");
    fireEvent.keyDown(pill, { key: "Enter" });
    expect(handler).toHaveBeenCalledWith("month");
  });

  it("calls onChange when Space is pressed on a focused pill", () => {
    const handler = vi.fn();
    render(<TimeFilter value="week" onChange={handler} />);
    const pill = screen.getByTestId("time-filter-month");
    fireEvent.keyDown(pill, { key: " " });
    expect(handler).toHaveBeenCalledWith("month");
  });

  it("ArrowRight moves selection to next pill and wraps across all 4 pills when includeAll is true", () => {
    const handler = vi.fn();
    render(<TimeFilter value="month" onChange={handler} includeAll />);
    fireEvent.keyDown(screen.getByTestId("time-filter-month"), { key: "ArrowRight" });
    expect(handler).toHaveBeenCalledWith("all");

    handler.mockClear();
    fireEvent.keyDown(screen.getByTestId("time-filter-all"), { key: "ArrowRight" });
    expect(handler).toHaveBeenCalledWith("today");
  });

  it("ArrowLeft wraps selection to last pill (month by default, all when includeAll is true)", () => {
    const handler = vi.fn();
    const { rerender } = render(<TimeFilter value="today" onChange={handler} />);
    fireEvent.keyDown(screen.getByTestId("time-filter-today"), { key: "ArrowLeft" });
    expect(handler).toHaveBeenCalledWith("month");

    handler.mockClear();
    rerender(<TimeFilter value="today" onChange={handler} includeAll />);
    fireEvent.keyDown(screen.getByTestId("time-filter-today"), { key: "ArrowLeft" });
    expect(handler).toHaveBeenCalledWith("all");
  });

  it("supports custom labels override", () => {
    render(
      <TimeFilter value="today" onChange={vi.fn()} labels={{ today: "Now" }} />
    );
    expect(screen.getByText("Now")).toBeInTheDocument();
    expect(screen.getByText("Last 7 days")).toBeInTheDocument();
  });

  it("has role=radiogroup on container and role=radio on each pill", () => {
    render(<TimeFilter value="week" onChange={vi.fn()} />);
    const group = screen.getByRole("radiogroup");
    expect(group).toBeInTheDocument();
    const radios = screen.getAllByRole("radio");
    expect(radios).toHaveLength(3);
  });
});
