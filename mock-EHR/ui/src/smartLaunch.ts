/**
 * The writer's launch address for reviewing a patient's existing runs and
 * care plans. A launch normally starts a new run; this intent tells the
 * writer to open without starting one. Authorization is unchanged.
 */
export function reviewLaunchUri(launchUri: string | undefined): string | undefined {
  if (!launchUri) return undefined;
  try {
    const url = new URL(launchUri);
    url.searchParams.set('intent', 'review');
    return url.toString();
  } catch {
    return undefined;
  }
}
