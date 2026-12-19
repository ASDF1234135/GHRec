import { useEffect, useRef, type RefObject } from "react";

/** Calls onVisible once, when at least half of the element is on screen. No callback = disabled. */
export function useImpression(ref: RefObject<Element | null>, onVisible?: () => void) {
  const cb = useRef(onVisible);
  cb.current = onVisible;
  const enabled = !!onVisible;

  useEffect(() => {
    const el = ref.current;
    if (!enabled || !el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      ([e]) => {
        if (e.isIntersecting) {
          cb.current?.();
          io.disconnect();
        }
      },
      { threshold: 0.5 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [ref, enabled]);
}
