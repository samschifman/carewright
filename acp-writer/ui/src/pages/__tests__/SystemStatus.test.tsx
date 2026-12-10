import { describe, it, expect } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { renderWithRouter } from "@app/test/renderWithRouter";
import { server } from "@app/mocks/server";
import { systemHealth } from "@app/mocks/fixtures";
import { SystemStatus } from "../SystemStatus";

describe("SystemStatus", () => {
  it("renders BFF-shaped health fields", async () => {
    renderWithRouter(<SystemStatus />);
    await waitFor(() => expect(screen.getByText("0.1.0")).toBeInTheDocument());
    expect(screen.getByText(/2 decisions deployed/)).toBeInTheDocument();
    expect(screen.getByText(/12 recommendations/)).toBeInTheDocument(); // recommendations
  });

  it("warns when artifact registration is incomplete", async () => {
    server.use(
      http.get("/api/v1/status", () =>
        HttpResponse.json({
          ...systemHealth,
          artifactRegistration: {
            complete: false,
            failures: [
              { cpgId: "acc-aha-hbp-2017", kind: "decision", name: "hypertension", code: "stale-downstream" },
            ],
          },
        }),
      ),
    );
    renderWithRouter(<SystemStatus />);
    await waitFor(() =>
      expect(screen.getByText("Guideline library is not fully loaded")).toBeInTheDocument(),
    );
    expect(
      screen.getByText(/1 artifact registration\(s\) are pending or failed/),
    ).toBeInTheDocument();
  });
});
