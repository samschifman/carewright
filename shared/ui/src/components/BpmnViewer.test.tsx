import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => {
  const zoom = vi.fn();
  const viewbox = vi.fn();
  const importXML = vi.fn();
  const layoutProcess = vi.fn();
  const mergeExpandedSubprocess = vi.fn();
  const destroy = vi.fn();
  const get = vi.fn(() => ({ zoom, viewbox }));
  const viewer = { destroy, get, importXML };
  return { destroy, get, importXML, layoutProcess, mergeExpandedSubprocess, viewer, zoom, viewbox };
});

vi.mock("bpmn-js/lib/NavigatedViewer", () => ({
  default: vi.fn(function MockNavigatedViewer() {
    return mocks.viewer;
  }),
}));
vi.mock("bpmn-auto-layout", () => ({ layoutProcess: mocks.layoutProcess }));
vi.mock("../utils/mergeExpandedSubprocess.js", () => ({
  mergeExpandedSubprocess: mocks.mergeExpandedSubprocess,
}));

import { BpmnViewer } from "./BpmnViewer";
import { getViewerConfig, loadViewerConfig, normalizeTrisotechUrl, setViewerConfig } from "../viewerConfig";
import { resetDesSession } from "../desSession";

const BPMN_NS = "http://www.omg.org/spec/BPMN/20100524/MODEL";
const BPMNDI_NS = "http://www.omg.org/spec/BPMN/20100524/DI";
const DC_NS = "http://www.omg.org/spec/DD/20100524/DC";
const noDiagramXml = `<bpmn:definitions xmlns:bpmn="${BPMN_NS}"/>`;
const diagramXml = `<bpmn:definitions xmlns:bpmn="${BPMN_NS}" xmlns:bpmndi="${BPMNDI_NS}"><bpmndi:BPMNDiagram id="diagram"/></bpmn:definitions>`;
const diagramWithBoundsXml = `<bpmn:definitions xmlns:bpmn="${BPMN_NS}" xmlns:bpmndi="${BPMNDI_NS}" xmlns:dc="${DC_NS}"><bpmndi:BPMNDiagram id="diagram"><bpmndi:BPMNPlane id="plane"><bpmndi:BPMNShape id="shape"><dc:Bounds x="100" y="40" width="100" height="80"/></bpmndi:BPMNShape></bpmndi:BPMNPlane></bpmndi:BPMNDiagram></bpmn:definitions>`;
const wait = (ms: number) => act(async () => { await new Promise((resolve) => setTimeout(resolve, ms)); });

describe("BpmnViewer", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.importXML.mockResolvedValue({ warnings: [] });
    mocks.layoutProcess.mockResolvedValue({ xml: "layout-output", warnings: [] });
    mocks.mergeExpandedSubprocess.mockResolvedValue({ xml: "laid-out-bpmn", warnings: [] });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("runs browser layout and merges main before importing XML without DI", async () => {
    render(<BpmnViewer xml={noDiagramXml} />);

    await waitFor(() => expect(mocks.importXML).toHaveBeenCalledWith("laid-out-bpmn"));
    expect(mocks.layoutProcess).toHaveBeenCalledWith(noDiagramXml);
    expect(mocks.mergeExpandedSubprocess).toHaveBeenCalledWith("layout-output");
    expect(mocks.zoom).toHaveBeenCalledWith("fit-viewport");
  });

  it("imports XML with existing DI without running auto-layout", async () => {
    render(<BpmnViewer xml={diagramXml} />);

    await waitFor(() => expect(mocks.importXML).toHaveBeenCalledWith(diagramXml));
    expect(mocks.layoutProcess).not.toHaveBeenCalled();
    expect(mocks.zoom).toHaveBeenCalledWith("fit-viewport");
  });

  it("fits diagrams from finite BPMN-DI bounds", async () => {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
      x: 0, y: 0, top: 0, right: 800, bottom: 320, left: 0,
      width: 800, height: 320, toJSON: () => ({}),
    } as DOMRect);
    render(<BpmnViewer xml={diagramWithBoundsXml} />);

    await waitFor(() => expect(mocks.viewbox).toHaveBeenCalled());
    expect(mocks.viewbox).toHaveBeenCalledWith({ x: -50, y: 0, width: 400, height: 160 });
    expect(mocks.zoom).not.toHaveBeenCalled();
  });

  it("shows an alert for malformed XML without importing or laying it out", async () => {
    render(<BpmnViewer xml="<bpmn:definitions" />);

    expect(await screen.findByText("BPMN diagram could not be rendered")).toBeTruthy();
    expect((screen.getByRole("figure", { hidden: true }) as HTMLElement).hidden).toBe(true);
    expect(mocks.importXML).not.toHaveBeenCalled();
    expect(mocks.layoutProcess).not.toHaveBeenCalled();
  });

  it("destroys the viewer when unmounted", () => {
    const { unmount } = render(<BpmnViewer xml={diagramXml} />);

    unmount();

    expect(mocks.destroy).toHaveBeenCalledOnce();
  });

  describe("with a Trisotech DES URL configured", () => {
    const signedIn = () => new Response(JSON.stringify({ data: { email: "user@example.com", groups: [] } }), { status: 200 });
    const signedOut = () => new Response(JSON.stringify({ data: { groups: [] } }), { status: 200 });
    let desFetch: ReturnType<typeof vi.fn>;

    beforeEach(() => {
      resetDesSession();
      setViewerConfig({ trisotechUrl: "https://des.example.com/" });
      desFetch = vi.fn(async () => signedIn());
      vi.stubGlobal("fetch", desFetch);
    });
    afterEach(() => {
      setViewerConfig({ trisotechUrl: null });
      vi.unstubAllGlobals();
    });

    it("posts the XML unchanged as multipart `model` into the embedded DES frame", async () => {
      const submitted: Array<Record<string, string>> = [];
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(function (this: HTMLFormElement) {
        submitted.push({
          action: this.action,
          enctype: this.enctype,
          method: this.method,
          target: this.target,
          model: (this.elements.namedItem("model") as HTMLInputElement).value,
        });
      });

      render(<BpmnViewer xml={noDiagramXml} title="Care process" />);

      await waitFor(() => expect(submit).toHaveBeenCalled());
      const frame = screen.getByTitle("Care process") as HTMLIFrameElement;
      expect(submitted.at(-1)).toEqual({
        action: "https://des.example.com/modeler/bpmnviewer/",
        enctype: "multipart/form-data",
        method: "post",
        target: frame.name,
        model: noDiagramXml,
      });
      expect(frame.tagName).toBe("IFRAME");
      expect(mocks.layoutProcess).not.toHaveBeenCalled();
      expect(mocks.importXML).not.toHaveBeenCalled();
    });

    it("waits until the frame is visible before posting", async () => {
      class StubResizeObserver { observe() {} disconnect() {} }
      vi.stubGlobal("ResizeObserver", StubResizeObserver);
      let width = 0;
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => ({
        x: 0, y: 0, top: 0, left: 0, right: width, bottom: width ? 320 : 0,
        width, height: width ? 320 : 0, toJSON: () => ({}),
      }) as DOMRect);
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      render(<BpmnViewer xml={diagramXml} />);
      await wait(250);
      expect(submit).not.toHaveBeenCalled();

      width = 800;
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      vi.unstubAllGlobals();
    });

    it("waits while a collapsed section hides the frame without shrinking it", async () => {
      class StubResizeObserver { observe() {} disconnect() {} }
      vi.stubGlobal("ResizeObserver", StubResizeObserver);
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
        x: 0, y: 0, top: 0, left: 0, right: 800, bottom: 560,
        width: 800, height: 560, toJSON: () => ({}),
      } as DOMRect);
      let expanded = false;
      const checkVisibility = vi.fn(() => expanded);
      Object.defineProperty(HTMLElement.prototype, "checkVisibility", {
        value: checkVisibility, configurable: true,
      });
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      try {
        render(<BpmnViewer xml={diagramXml} />);
        await wait(250);
        expect(submit).not.toHaveBeenCalled();
        expect(checkVisibility).toHaveBeenCalledWith({ visibilityProperty: true });

        expanded = true;
        await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      } finally {
        delete (HTMLElement.prototype as { checkVisibility?: unknown }).checkVisibility;
        vi.unstubAllGlobals();
      }
    });

    it("asks the user to sign in instead of posting, then posts once DES has a session", async () => {
      desFetch.mockImplementation(async () => signedOut());
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      render(<BpmnViewer xml={diagramXml} />);

      const signIn = await screen.findByRole("link", { name: "Sign in" });
      expect(signIn.getAttribute("href")).toBe("https://des.example.com/");
      expect(signIn.getAttribute("target")).toBe("_blank");
      expect(desFetch).toHaveBeenCalledWith(
        "https://des.example.com/publicapi/login",
        expect.objectContaining({ credentials: "include" }),
      );
      await wait(250);
      expect(submit).not.toHaveBeenCalled();

      desFetch.mockImplementation(async () => signedIn());
      window.dispatchEvent(new Event("focus"));

      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      expect(screen.queryByRole("link", { name: "Sign in" })).toBeNull();
    });

    it("waits while DES is unreachable and posts once it responds", async () => {
      resetDesSession({ recheckMs: 20 });
      desFetch.mockRejectedValueOnce(new TypeError("Failed to fetch"));
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      render(<BpmnViewer xml={diagramXml} />);

      expect(await screen.findByText("Waiting for Trisotech Digital Enterprise Server…")).toBeTruthy();
      expect(submit).not.toHaveBeenCalled();
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
    });

    it("gives up without posting when DES stays unreachable, and offers to try again", async () => {
      resetDesSession({ recheckMs: 10 });
      desFetch.mockRejectedValue(new TypeError("Failed to fetch"));
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      render(<BpmnViewer xml={diagramXml} />);
      expect(await screen.findByText("Trisotech Digital Enterprise Server is not responding.")).toBeTruthy();
      const calls = desFetch.mock.calls.length;
      expect(calls).toBe(10);
      await wait(100);
      expect(desFetch).toHaveBeenCalledTimes(calls);
      expect(submit).not.toHaveBeenCalled();

      desFetch.mockImplementation(async () => signedIn());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(submit).toHaveBeenCalledOnce());
      expect(screen.queryByText("Trisotech Digital Enterprise Server is not responding.")).toBeNull();
    });

    it("asks to sign in when DES comes back without a session", async () => {
      resetDesSession({ recheckMs: 10 });
      desFetch.mockRejectedValue(new TypeError("Failed to fetch"));
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      render(<BpmnViewer xml={diagramXml} />);
      await screen.findByText("Trisotech Digital Enterprise Server is not responding.");

      desFetch.mockImplementation(async () => signedOut());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(await screen.findByRole("link", { name: "Sign in" })).toBeTruthy();
      expect(submit).not.toHaveBeenCalled();
    });


    it("shows an alert for malformed XML without posting it", async () => {
      const submit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);

      render(<BpmnViewer xml="<bpmn:definitions" />);

      expect(await screen.findByText("BPMN diagram could not be rendered")).toBeTruthy();
      expect(submit).not.toHaveBeenCalled();
    });
  });
});

describe("normalizeTrisotechUrl", () => {
  it.each([
    ["https://des.example.com", "https://des.example.com"],
    [" https://des.example.com/tenant/ ", "https://des.example.com/tenant"],
    ["http://localhost:8080/", "http://localhost:8080"],
  ])("accepts %j", (input, expected) => {
    expect(normalizeTrisotechUrl(input)).toBe(expected);
  });

  it.each([
    "", "http://des.example.com", "javascript:alert(1)", "https://user:pw@des.example.com",
    "https://des.example.com/?x=1", "not a url", 42,
  ])("rejects %j", (input) => {
    expect(normalizeTrisotechUrl(input)).toBeNull();
  });
});

describe("loadViewerConfig", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setViewerConfig({ trisotechUrl: null });
  });

  it("reads the Trisotech URL from /viewer-config.json", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ trisotechUrl: "https://des.example.com/" }),
      { headers: { "content-type": "application/json" } },
    )));

    expect(await loadViewerConfig()).toEqual({ trisotechUrl: "https://des.example.com" });
    expect(getViewerConfig().trisotechUrl).toBe("https://des.example.com");
  });

  it("falls back to bpmn.io when the SPA serves index.html instead", async () => {
    setViewerConfig({ trisotechUrl: "https://des.example.com" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html></html>", {
      headers: { "content-type": "text/html" },
    })));

    expect(await loadViewerConfig()).toEqual({ trisotechUrl: null });
  });
});
