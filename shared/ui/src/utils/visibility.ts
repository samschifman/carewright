// PatternFly 6 collapses sections with `visibility: hidden` and `max-height: 0`
// rather than `display: none`, so a collapsed frame keeps its size.
function isRendered(element: HTMLElement): boolean {
  const check = (element as HTMLElement & {
    checkVisibility?: (options?: { visibilityProperty?: boolean }) => boolean;
  }).checkVisibility;
  if (typeof check === "function" && !check.call(element, { visibilityProperty: true })) {
    return false;
  }
  for (let parent = element.parentElement; parent; parent = parent.parentElement) {
    const style = window.getComputedStyle(parent);
    if (style.overflow !== "visible" && parent.getBoundingClientRect().height === 0) return false;
  }
  return true;
}

/** Resolve `true` once the element has a size and is not hidden, `false` if cancelled. */
export function waitForVisibleContainer(container: HTMLElement): {
  promise: Promise<boolean>;
  cancel: () => void;
} {
  if (typeof ResizeObserver === "undefined") {
    return { promise: Promise.resolve(true), cancel: () => undefined };
  }

  let observer: ResizeObserver | undefined;
  let interval: number | undefined;
  let finish: ((visible: boolean) => void) | undefined;
  const promise = new Promise<boolean>((resolve) => {
    finish = (visible) => {
      observer?.disconnect();
      if (interval !== undefined) window.clearInterval(interval);
      resolve(visible);
    };

    const check = () => {
      const { width, height } = container.getBoundingClientRect();
      if (width > 0 && height > 0 && isRendered(container)) finish?.(true);
    };

    observer = new ResizeObserver(check);
    observer.observe(container);
    interval = window.setInterval(check, 100);
    check();
  });

  return { promise, cancel: () => finish?.(false) };
}
