import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { GoalCard } from "../GoalCard";

describe("GoalCard", () => {
  it("reveals target, rationale, and sources when the provenance section is expanded", () => {
    render(
      <GoalCard
        goal={{
          id: "g1",
          description: "Achieve HbA1c < 7%",
          rationale: "Glycemic control per ADA 2024",
          target: "HbA1c < 7 %",
          sourceCpgId: "ada-2024",
          sourceRecommendationId: "rec-1",
        }}
      />,
    );
    expect(screen.getByText("Achieve HbA1c < 7%")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /provenance/i }));
    expect(screen.getByText("HbA1c < 7 %")).toBeInTheDocument();
    expect(screen.getByText("Glycemic control per ADA 2024")).toBeInTheDocument();
    expect(screen.getByText("ada-2024")).toBeInTheDocument();
    expect(screen.getByText("rec-1")).toBeInTheDocument();
  });

  it("shows the guideline title and version and the recommendation source", () => {
    render(
      <GoalCard
        goal={{
          id: "g3",
          description: "Lower LDL",
          sourceCpgId: "CPG-A",
          sourceRecommendationIds: ["rec-a"],
          sourceGuideline: {
            cpgId: "CPG-A",
            title: "Lipid guideline",
            version: "2026.1",
          },
          sourceRecommendations: [{
            id: "rec-a",
            title: "LDL target",
            section: "Treatment targets",
            pages: "p. 3",
            text: "Aim for LDL below 70 mg/dL.",
          }],
        }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /provenance/i }));
    expect(screen.getByText("Lipid guideline (2026.1)")).toBeInTheDocument();
    expect(screen.getByText("LDL target")).toBeInTheDocument();
    expect(screen.getByText("Treatment targets · p. 3")).toBeInTheDocument();
    expect(screen.getByText("Aim for LDL below 70 mg/dL.")).toBeInTheDocument();
  });

  it("opens provenance by default when the item has a citation finding", () => {
    render(
      <GoalCard
        highlightProvenance
        goal={{
          id: "g4",
          description: "Lower LDL",
          sourceCpgId: "CPG-A",
          sourceGuideline: { cpgId: "CPG-A", title: "Lipid guideline" },
        }}
      />,
    );
    expect(
      screen.getByRole("button", { name: /provenance/i }),
    ).toHaveAttribute("aria-expanded", "true");
  });

  it("renders only the description when no provenance is present", () => {
    render(<GoalCard goal={{ id: "g2", description: "Bare goal" }} />);
    expect(screen.getByText("Bare goal")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /provenance/i })).not.toBeInTheDocument();
  });
});
