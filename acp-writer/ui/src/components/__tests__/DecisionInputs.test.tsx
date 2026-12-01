import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { DecisionInputs } from "../DecisionInputs";
import type { DecisionSummary } from "@app/api/models";

const decisions: DecisionSummary[] = [
  {
    modelId: "unit-metric-check",
    modelName: "Unit Metric Check",
    sourceCpg: "CPG-A",
    status: "evaluated",
    inputs: [
      {
        name: "Metric Value",
        value: 130,
        sourceValue: 130,
        sourceUnit: "mm[Hg]",
        expectedUnit: "mm[Hg]",
        unitStatus: "match",
      },
      {
        name: "Other Value",
        value: null,
        sourceValue: 17.3,
        sourceUnit: "kPa",
        expectedUnit: "mm[Hg]",
        unitStatus: "unsupported",
      },
    ],
    outputs: { Band: "high" },
  },
];

describe("DecisionInputs", () => {
  it("renders nothing without decisions", () => {
    const { container } = render(<DecisionInputs decisions={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the value, source unit, expected unit and status per input", () => {
    render(<DecisionInputs decisions={decisions} />);
    fireEvent.click(screen.getByRole("button", { name: /decision inputs/i }));
    expect(screen.getByText(/Unit Metric Check/)).toBeInTheDocument();
    expect(screen.getByText(/CPG-A/)).toBeInTheDocument();
    expect(screen.getByText("Metric Value")).toBeInTheDocument();
    expect(screen.getByText("130")).toBeInTheDocument();
    expect(screen.getAllByText("mm[Hg]")).toHaveLength(3);
    expect(screen.getByText("match")).toBeInTheDocument();
    expect(screen.getByText("Other Value")).toBeInTheDocument();
    expect(screen.getByText("kPa")).toBeInTheDocument();
    expect(screen.getByText("unsupported")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});
