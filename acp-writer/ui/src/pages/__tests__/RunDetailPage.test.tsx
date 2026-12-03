import { describe, it, expect } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { renderWithRouter } from "@app/test/renderWithRouter";
import { RunDetailPage } from "../RunDetailPage";

describe("RunDetailPage", () => {
  it("renders the server-authored stepper and patient while running", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-123",
    });
    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Care Plan Run — Ada Lovelace",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("DMN decisions evaluated")).toBeInTheDocument();
    // running -> no review panel yet
    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
  });

  it("shows the review panel when awaiting care-plan review", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-review",
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /approve/i })).toBeInTheDocument(),
    );
    expect(screen.getByText("Achieve HbA1c < 7%")).toBeInTheDocument();
  });

  it("shows blocking findings when the run awaits review without a care plan", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-blocked",
    });
    expect(
      await screen.findByText(/cannot be reviewed while it has blocking findings/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/this plan cannot be approved/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /approve/i })).not.toBeInTheDocument();
  });
});

describe("RunDetailPage allergies", () => {
  it("renders the recorded allergies with criticality and reactions", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-review",
    });
    expect(await screen.findByText("Penicillin")).toBeInTheDocument();
    expect(screen.getByText(/criticality: high/)).toBeInTheDocument();
    expect(screen.getByText(/reactions: Anaphylaxis/)).toBeInTheDocument();
  });

  it("renders the safety review block with the assessment and rationale", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-review",
    });
    expect(await screen.findByText("Safety review")).toBeInTheDocument();
    expect(screen.getByText(/Penicillin — conflict: Overlaps an activity/)).toBeInTheDocument();
  });

  it("says when no allergies were recorded", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-no-allergies",
    });
    expect(
      await screen.findByText("No allergies recorded in the patient summary."),
    ).toBeInTheDocument();
  });

  it("says when allergy information was not available", async () => {
    renderWithRouter(<RunDetailPage />, {
      routePath: "/runs/:runId",
      initialPath: "/runs/run-allergies-unavailable",
    });
    expect(
      await screen.findByText(
        "Allergy information was not available in the patient summary.",
      ),
    ).toBeInTheDocument();
  });
});
