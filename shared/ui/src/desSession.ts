import { useEffect, useSyncExternalStore } from "react";

/**
 * Whether the browser holds a Trisotech DES session. DES drops a model POSTed
 * through its sign-in redirect, so viewers post only once this is "signed-in".
 * "unreachable" means DES could not be reached; viewers wait and retry.
 * "unavailable" means DES stayed unreachable for about 30 s; checking stops
 * until the user asks to try again, and nothing is posted.
 * "unknown" means DES gave an unexpected answer; viewers then post anyway.
 */
export type DesSessionState = "checking" | "signed-in" | "signed-out" | "unreachable" | "unavailable" | "unknown";

let recheckMs = 3000;
// About 30 s at the default interval before giving up on an unreachable DES.
const MAX_UNREACHABLE = 10;

/**
 * Ask DES who is signed in, with the user's DES cookies. /publicapi/login
 * answers 200 either way; its data carries an email only when signed in.
 */
export async function checkDesSession(baseUrl: string): Promise<Exclude<DesSessionState, "checking">> {
  try {
    const response = await fetch(`${baseUrl}/publicapi/login`, {
      credentials: "include",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) return "unknown";
    const body = (await response.json().catch(() => null)) as { data?: { email?: unknown } } | null;
    if (!body || typeof body !== "object") return "unknown";
    return body.data?.email ? "signed-in" : "signed-out";
  } catch {
    // DES down/restarting, untrusted certificate, or CORS refused.
    return "unreachable";
  }
}

// One shared check per page, however many viewers are mounted.
let state: DesSessionState = "checking";
let stateUrl: string | null = null;
let pending: Promise<void> | null = null;
let unreachableCount = 0;
let timer: ReturnType<typeof setInterval> | undefined;
const listeners = new Set<() => void>();

function setState(next: DesSessionState) {
  if (next === state) return;
  state = next;
  listeners.forEach((listener) => listener());
}

function refresh(): Promise<void> {
  if (!stateUrl) return Promise.resolve();
  pending ??= runCheck(stateUrl).finally(() => {
    pending = null;
  });
  return pending;
}

async function runCheck(url: string) {
  let next = await checkDesSession(url);
  if (url !== stateUrl) return;
  if (next === "unreachable") {
    // A frame posted now would show the browser's error page, so retry for a
    // while, then give up without posting.
    unreachableCount += 1;
    if (unreachableCount >= MAX_UNREACHABLE) next = "unavailable";
  } else {
    unreachableCount = 0;
  }
  setState(next);
  if (needsRecheck() && listeners.size > 0) startPolling();
  else stopPolling();
}

function needsRecheck() {
  return isWaiting(state);
}

function isWaiting(value: DesSessionState) {
  return value === "signed-out" || value === "unreachable";
}

function onFocus() {
  if (needsRecheck()) void refresh();
}

function stopPolling() {
  clearInterval(timer);
  timer = undefined;
  window.removeEventListener("focus", onFocus);
}

function startPolling() {
  if (timer) return;
  timer = setInterval(() => void refresh(), recheckMs);
  window.addEventListener("focus", onFocus);
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      stopPolling();
      // Re-check when viewers next mount; the DES session may have expired.
      state = "checking";
      unreachableCount = 0;
    }
  };
}

/** Start waiting for DES again after it was given up on as unavailable. */
export async function retryDesSession(): Promise<void> {
  unreachableCount = 0;
  setState("unreachable");
  await refresh();
}

/** Shared DES sign-in state; re-checks every few seconds while signed out. */
export function useDesSession(baseUrl: string): DesSessionState {
  const current = useSyncExternalStore(subscribe, () => state);

  useEffect(() => {
    if (stateUrl !== baseUrl) {
      stateUrl = baseUrl;
      state = "checking";
    }
    if (state === "checking") void refresh();
    else if (needsRecheck()) startPolling();
  }, [baseUrl]);

  return current;
}

/** Test hook: forget the shared state between tests. */
export function resetDesSession(options: { recheckMs?: number } = {}) {
  stopPolling();
  recheckMs = options.recheckMs ?? 3000;
  state = "checking";
  stateUrl = null;
  pending = null;
  unreachableCount = 0;
  listeners.clear();
}
