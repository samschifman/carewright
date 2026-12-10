import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ReviewFindings } from "../ReviewFindings";
import { advisoryFinding, blockingFinding } from "@app/mocks/fixtures";

describe("ReviewFindings", () => {
  it("renders nothing for an empty list", () => {
    const { container } = render(<ReviewFindings findings={[]} acknowledged={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders blocking findings as a danger alert with detail", async () => {
    render(<ReviewFindings findings={[blockingFinding]} acknowledged={[]} />);
    expect(screen.getByText(/this plan cannot be approved/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /details/i }));
    expect(screen.getByText(blockingFinding.detail![0])).toBeInTheDocument();
  });

  it("reports advisory toggles", async () => {
    const onToggle = vi.fn();
    render(<ReviewFindings findings={[advisoryFinding]} acknowledged={[]} onToggle={onToggle} />);
    expect(screen.getByText(/review and accept before approving/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: advisoryFinding.message }));
    expect(onToggle).toHaveBeenCalledWith(advisoryFinding.id, true);
  });
});
