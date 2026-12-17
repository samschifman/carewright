/**
 * Deploy-time model viewer configuration, served by each UI's nginx as
 * `/viewer-config.json` from the `TRISOTECH_DES_URL` container env var.
 */
export interface ViewerConfig {
  /** Trisotech DES base URL; null means the built-in bpmn.io viewer is used. */
  trisotechUrl: string | null;
}

const DEFAULT_CONFIG: ViewerConfig = { trisotechUrl: null };

let current: ViewerConfig = DEFAULT_CONFIG;

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

/**
 * Accept only a plain https URL (no credentials, query or fragment), without a
 * trailing slash. Plain http is allowed for a local DES on a loopback host.
 */
export function normalizeTrisotechUrl(value: unknown): string | null {
  if (typeof value !== "string" || value.trim() === "") return null;
  let url: URL;
  try {
    url = new URL(value.trim());
  } catch {
    return null;
  }
  const secure = url.protocol === "https:" || (url.protocol === "http:" && LOOPBACK_HOSTS.has(url.hostname));
  if (!secure || url.username || url.password || url.search || url.hash) {
    return null;
  }
  return url.origin + url.pathname.replace(/\/+$/, "");
}

export async function loadViewerConfig(): Promise<ViewerConfig> {
  try {
    const response = await fetch("/viewer-config.json", { cache: "no-store" });
    // The SPA fallback serves index.html for unknown paths (e.g. the Vite dev server).
    if (response.ok && (response.headers.get("content-type") ?? "").includes("json")) {
      const body = (await response.json()) as { trisotechUrl?: unknown };
      const trisotechUrl = normalizeTrisotechUrl(body.trisotechUrl);
      if (typeof body.trisotechUrl === "string" && body.trisotechUrl.trim() !== "" && !trisotechUrl) {
        console.warn("Ignoring invalid TRISOTECH_DES_URL; using the built-in BPMN viewer.");
      }
      current = { trisotechUrl };
      return current;
    }
  } catch {
    // Fall through to the default viewer.
  }
  current = DEFAULT_CONFIG;
  return current;
}

export function getViewerConfig(): ViewerConfig {
  return current;
}

export function setViewerConfig(config: ViewerConfig): void {
  current = { trisotechUrl: normalizeTrisotechUrl(config.trisotechUrl) };
}
