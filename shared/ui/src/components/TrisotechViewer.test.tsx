import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TrisotechViewer } from "./TrisotechViewer";
import { resetDesSession } from "../desSession";

describe("TrisotechViewer", () => {
  beforeEach(() => {
    resetDesSession();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ data: { email: "user@example.com" } }), { status: 200 },
    )));
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("posts DMN to the DES DMN viewer", async () => {
    const xml = `<definitions xmlns="https://www.omg.org/spec/DMN/20211108/MODEL/"/>`;
    const submitted: Array<{ action: string; model: string }> = [];
    vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(function (this: HTMLFormElement) {
      submitted.push({
        action: this.action,
        model: (this.elements.namedItem("model") as HTMLInputElement).value,
      });
    });

    render(<TrisotechViewer notation="dmn" xml={xml} baseUrl="https://des.example.com" />);

    await waitFor(() => expect(submitted).toHaveLength(1));
    expect(submitted[0]).toEqual({ action: "https://des.example.com/modeler/dmnviewer/", model: xml });
    expect(screen.getByTitle("DMN diagram").tagName).toBe("IFRAME");
  });

  it("hides the empty frame when the XML is malformed", async () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

    render(<TrisotechViewer notation="dmn" xml="<text></inputEntry>" baseUrl="https://des.example.com" />);

    expect(await screen.findByText("DMN diagram could not be rendered")).toBeTruthy();
    expect(screen.getByTitle("DMN diagram").parentElement?.hidden).toBe(true);
    expect(submit).not.toHaveBeenCalled();
  });
});
