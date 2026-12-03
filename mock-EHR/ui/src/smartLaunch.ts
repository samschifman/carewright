/**
 * The writer's launch address for reviewing a patient's existing runs and
 * care plans. The registered address starts a new run on every launch; the
 * writer serves this one beside it, which authorizes the same way and starts
 * none. It is a separate path so that a writer without it answers "not found"
 * rather than starting a run.
 */
export function reviewLaunchUri(launchUri: string | undefined): string | undefined {
  if (!launchUri) return undefined;
  try {
    const url = new URL(launchUri);
    url.pathname = url.pathname.replace(/\/+$/, '') + '/review';
    return url.toString();
  } catch {
    return undefined;
  }
}
