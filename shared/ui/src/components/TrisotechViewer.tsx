import { useEffect, useId, useRef, useState } from "react";
import { Alert, Button, Spinner } from "@patternfly/react-core";
import { retryDesSession, useDesSession } from "../desSession";
import { waitForVisibleContainer } from "../utils/visibility";
import { xmlParseError } from "../utils/xmlParseError";

export type TrisotechNotation = "bpmn" | "dmn";

export interface TrisotechViewerProps {
  /** Model XML, posted to DES unchanged. */
  xml: string;
  /** Selects the DES viewer: `<DES>/modeler/<notation>viewer/`. */
  notation: TrisotechNotation;
  /** Normalized DES base URL (see `getViewerConfig().trisotechUrl`). */
  baseUrl: string;
  height?: number;
  title?: string;
  /** Title of the alert shown when the XML is malformed. */
  errorTitle?: string;
}

const NOTATION_LABEL: Record<TrisotechNotation, string> = { bpmn: "BPMN", dmn: "DMN" };

const frameBorderStyle = {
  border: "1px solid var(--pf-t--global--border--color--default, #c7c7c7)",
  borderRadius: "var(--pf-t--global--border--radius--small, 6px)",
} as const;

// Sign-in / waiting placeholder: a compact bordered box where the frame goes.
const placeholderStyle = {
  ...frameBorderStyle,
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  flexWrap: "wrap",
  gap: 12,
  minHeight: 96,
  padding: 16,
  color: "var(--pf-t--global--text--color--subtle, #4d4d4d)",
} as const;

/**
 * Trisotech DES viewer: POSTs the XML unchanged (`model` field) into an
 * embedded frame. The user's DES session cookie authenticates the request, so
 * DES must allow framing by this origin and issue its session cookie with
 * SameSite=None.
 */
export function TrisotechViewer({
  xml,
  notation,
  baseUrl,
  // Taller default: DES's own toolbar, tabs and scrollbars take ~80px.
  height = 560,
  title = `${NOTATION_LABEL[notation]} diagram`,
  errorTitle = `${NOTATION_LABEL[notation]} diagram could not be rendered`,
}: TrisotechViewerProps) {
  const formRef = useRef<HTMLFormElement>(null);
  const modelRef = useRef<HTMLInputElement>(null);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const frameName = `trisotech-${notation}-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const [renderError, setRenderError] = useState<string | null>(null);
  const session = useDesSession(baseUrl);
  // DES's sign-in redirect drops a POSTed model, so post only with a session.
  // If DES answers unexpectedly, post anyway.
  const canPost = session === "signed-in" || session === "unknown";

  useEffect(() => {
    const form = formRef.current;
    const model = modelRef.current;
    const frame = frameRef.current;
    if (!xml || !form || !model || !frame) return;
    const error = xmlParseError(xml);
    setRenderError(error);
    if (error || !canPost) return;

    // DES measures label text on load; a hidden frame (e.g. a collapsed
    // section) measures zero and renders the diagram without names.
    const visibilityWait = waitForVisibleContainer(frame);
    let cancelled = false;
    void visibilityWait.promise.then((visible) => {
      if (!visible || cancelled) return;
      model.value = xml;
      form.submit();
    });
    return () => {
      cancelled = true;
      visibilityWait.cancel();
    };
  }, [xml, baseUrl, canPost]);

  return (
    <div style={{ marginBlock: "var(--pf-t--global--spacer--md, 16px)" }}>
      {renderError && (
        <Alert variant="danger" title={errorTitle} isInline style={{ marginBottom: 8 }}>
          {renderError}
        </Alert>
      )}
      {session === "signed-out" && !renderError && (
        <div style={placeholderStyle}>
          <span>Sign in to Trisotech Digital Enterprise Server to view this diagram.</span>
          <Button
            variant="secondary"
            size="sm"
            component="a"
            href={`${baseUrl}/`}
            target="_blank"
            rel="noopener noreferrer"
          >
            Sign in
          </Button>
        </div>
      )}
      {session === "unreachable" && !renderError && (
        <div style={placeholderStyle}>
          <Spinner size="md" aria-hidden />
          <span>Waiting for Trisotech Digital Enterprise Server…</span>
        </div>
      )}
      {session === "unavailable" && !renderError && (
        <div style={placeholderStyle}>
          <span>Trisotech Digital Enterprise Server is not responding.</span>
          <Button variant="secondary" size="sm" onClick={() => void retryDesSession()}>
            Try again
          </Button>
        </div>
      )}
      <form
        ref={formRef}
        method="post"
        encType="multipart/form-data"
        action={`${baseUrl}/modeler/${notation}viewer/`}
        target={frameName}
        rel="noreferrer"
        hidden
      >
        <input ref={modelRef} type="hidden" name="model" />
      </form>
      <div
        hidden={
          renderError !== null ||
          session === "signed-out" || session === "unreachable" || session === "unavailable"
        }
        style={{ ...frameBorderStyle, height, minHeight: 200, resize: "vertical", overflow: "hidden" }}
      >
        <iframe
          ref={frameRef}
          name={frameName}
          title={title}
          referrerPolicy="no-referrer"
          style={{ display: "block", width: "100%", height: "100%", border: 0 }}
        />
      </div>
    </div>
  );
}
