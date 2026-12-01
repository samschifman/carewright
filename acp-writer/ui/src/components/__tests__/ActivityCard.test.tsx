import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { ActivityCard } from "../ActivityCard";

describe("ActivityCard", () => {
  it("reveals provenance fields when the section is expanded", () => {
    render(
      <ActivityCard
        activity={{
          id: "a1",
          description: "Metformin 500mg twice daily",
          dose: "500mg",
          route: "oral",
          frequency: "twice daily",
          specialty: "endocrinology",
          sourceCpg: "ada-2024",
          sourceRecommendationId: "rec-9",
          clinicalRationale: "First-line for T2DM.",
        }}
      />,
    );
    expect(screen.getByText("Metformin 500mg twice daily")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /provenance/i }));
    expect(screen.getByText("500mg · oral · twice daily")).toBeInTheDocument();
    expect(screen.getByText("endocrinology")).toBeInTheDocument();
    expect(screen.getByText("ada-2024")).toBeInTheDocument();
    expect(screen.getByText("rec-9")).toBeInTheDocument();
    expect(screen.getByText("First-line for T2DM.")).toBeInTheDocument();
  });

  it("renders legacy detail when no structured provenance is present", () => {
    render(
      <ActivityCard
        activity={{ id: "a2", description: "HbA1c recheck", detail: "in 3 months" }}
      />,
    );
    expect(screen.getByText("HbA1c recheck")).toBeInTheDocument();
    expect(screen.getByText("in 3 months")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /provenance/i })).not.toBeInTheDocument();
  });

  it("keeps legacy detail visible when automation exists without provenance", () => {
    render(
      <ActivityCard
        activity={{
          id: "a4",
          description: "Home readings",
          detail: "Review weekly",
          automations: [{
            id: "automation-1",
            templateRefs: [{ templateId: "home-bp-monitoring", version: "a".repeat(12) }],
            activityIds: ["a4"],
            enabled: true,
            revision: "b".repeat(12),
            bpmnXml: "<bpmn:definitions />",
            capabilitiesUsed: [],
            bindings: [],
            validation: { status: "valid", rungsPassed: [] },
          }],
        }}
      />,
    );
    expect(screen.getByText("Review weekly")).toBeInTheDocument();
  });

  it("shows the guideline title and version and the recommendation source", () => {
    render(
      <ActivityCard
        activity={{
          id: "a5",
          description: "Start a statin",
          sourceCpg: "CPG-A",
          sourceRecommendationId: "rec-a",
          sourceRecommendationIds: ["rec-a"],
          sourceGuideline: {
            cpgId: "CPG-A",
            title: "Lipid guideline",
            version: "2026.1",
          },
          sourceRecommendations: [{
            id: "rec-a",
            title: "Statin therapy",
            section: "Pharmacologic treatment",
            pages: "pp. 4-6",
            text: "Start a moderate-intensity statin.",
          }],
        }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /provenance/i }));
    expect(screen.getByText("Lipid guideline (2026.1)")).toBeInTheDocument();
    expect(screen.getByText("Statin therapy")).toBeInTheDocument();
    expect(screen.getByText("Pharmacologic treatment · pp. 4-6")).toBeInTheDocument();
    expect(screen.getByText("Source text")).toBeInTheDocument();
    expect(screen.getByText("Start a moderate-intensity statin.")).toBeInTheDocument();
  });

  it("says version not recorded when the guideline has no version", () => {
    render(
      <ActivityCard
        activity={{
          id: "a6",
          description: "Activity",
          sourceCpg: "CPG-A",
          sourceGuideline: { cpgId: "CPG-A", title: "Lipid guideline" },
        }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /provenance/i }));
    expect(
      screen.getByText("Lipid guideline (version not recorded)"),
    ).toBeInTheDocument();
  });

  it("opens provenance by default when the item has a citation finding", () => {
    render(
      <ActivityCard
        highlightProvenance
        activity={{
          id: "a7",
          description: "Activity",
          sourceCpg: "CPG-A",
          sourceGuideline: { cpgId: "CPG-A", title: "Lipid guideline" },
        }}
      />,
    );
    expect(
      screen.getByRole("button", { name: /provenance/i }),
    ).toHaveAttribute("aria-expanded", "true");
  });

  it("keeps provenance collapsed by default without a finding", () => {
    render(
      <ActivityCard
        activity={{
          id: "a8",
          description: "Activity",
          sourceCpg: "CPG-A",
          sourceGuideline: { cpgId: "CPG-A", title: "Lipid guideline" },
        }}
      />,
    );
    expect(
      screen.getByRole("button", { name: /provenance/i }),
    ).toHaveAttribute("aria-expanded", "false");
  });

  it("renders without any optional fields", () => {
    render(<ActivityCard activity={{ id: "a3", description: "Bare activity" }} />);
    expect(screen.getByText("Bare activity")).toBeInTheDocument();
  });
});
