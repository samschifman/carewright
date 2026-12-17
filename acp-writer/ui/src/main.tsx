import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@cpg-to-acp/ui-shared/dist/index.css";
import "@patternfly/react-core/dist/styles/base.css";
import "@patternfly/chatbot/dist/css/main.css";
import { loadViewerConfig } from "@cpg-to-acp/ui-shared";
import { App } from "./App";

async function enableMocking() {
  if (
    import.meta.env.VITE_USE_MOCKS !== "true" &&
    import.meta.env.VITE_MOCK_SCENARIO !== "slice"
  ) return;
  const { worker } = await import("./mocks/browser");
  await worker.start({ onUnhandledRequest: "bypass" });
}

enableMocking().then(loadViewerConfig).then(() => {
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
});
