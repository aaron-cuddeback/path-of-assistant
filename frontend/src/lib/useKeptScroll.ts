"use client";

import { useCallback, useLayoutEffect, useRef } from "react";

// Closer to the end than this counts as "at the end": new content keeps it in view
const END_GAP_PX = 40;

interface KeptScrollPosition {
  top: number;
  atEnd: boolean;
}

function bindScrollAndResize(
  el: HTMLDivElement,
  kept: { current: KeptScrollPosition },
  restore: () => void
): () => void {
  let width = el.clientWidth;
  let height = el.clientHeight;
  restore();
  const onScroll = () => {
    // The window is being resized (it grows when the drawer opens): the browser moved the
    // content, not the reader. The observer below puts the position back.
    if (el.clientWidth !== width || el.clientHeight !== height) return;
    kept.current = {
      top: el.scrollTop,
      atEnd: el.scrollHeight - el.scrollTop - el.clientHeight <= END_GAP_PX,
    };
  };
  const observer = new ResizeObserver(() => {
    width = el.clientWidth;
    height = el.clientHeight;
    restore();
  });
  el.addEventListener("scroll", onScroll, { passive: true });
  observer.observe(el);
  return () => {
    el.removeEventListener("scroll", onScroll);
    observer.disconnect();
  };
}

/**
 * Keeps the reading position of a scroll area that is removed from the page and added again
 * (the overlay drawer is, every time it closes or changes tab). At the end it follows new content.
 *
 * `attach` is the `ref` of the scroll area; `follow` jumps to the end and stays there.
 */
export function useKeptScroll(content: unknown) {
  const elRef = useRef<HTMLDivElement | null>(null);
  const kept = useRef<KeptScrollPosition>({ top: 0, atEnd: true });

  const restore = useCallback(() => {
    const el = elRef.current;
    if (!el) return;
    if (kept.current.atEnd) {
      el.scrollTop = el.scrollHeight;
      kept.current.top = el.scrollTop;
    } else {
      el.scrollTop = kept.current.top;
    }
  }, []);

  const attach = useCallback(
    (el: HTMLDivElement | null) => {
      if (!el) return;
      elRef.current = el;
      const unbind = bindScrollAndResize(el, kept, restore);
      return () => {
        unbind();
        elRef.current = null;
      };
    },
    [restore]
  );

  useLayoutEffect(() => {
    const el = elRef.current;
    // Above the last known end: the reader has just scrolled up, so leave the position alone
    if (el && kept.current.atEnd && el.scrollTop >= kept.current.top - 2) restore();
  }, [content, restore]);

  const follow = useCallback(() => {
    kept.current = { top: 0, atEnd: true };
  }, []);

  return { attach, follow };
}
