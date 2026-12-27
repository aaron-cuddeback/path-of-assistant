export const CHAT_FOLLOW_RELATCH_PX = 120;
export const CHAT_SCROLL_UP_THRESHOLD_PX = 4;
export const CHAT_PREPEND_TRIGGER_PX = 80;

export interface ChatScrollMetrics {
  scrollTop: number;
  scrollHeight: number;
  clientHeight: number;
}

export interface ChatScrollRestoreAnchor {
  scrollHeight: number;
  scrollTop: number;
}

export interface ChatScrollTransition {
  follow: boolean;
  lastScrollTop: number;
  nextVisibleCount: number;
  prependAnchor: ChatScrollRestoreAnchor | null;
}

export function shouldDisengageFollowOnWheel(deltaY: number, scrollTop: number): boolean {
  return deltaY < 0 && scrollTop > 0;
}

function nextFollowState(
  scrollTop: number,
  lastScrollTop: number,
  distance: number,
  prevFollow: boolean
): boolean {
  if (scrollTop < lastScrollTop && distance > CHAT_SCROLL_UP_THRESHOLD_PX) {
    return false;
  }
  if (distance < CHAT_FOLLOW_RELATCH_PX) {
    return true;
  }
  return prevFollow;
}

export function evaluateChatScroll(
  metrics: ChatScrollMetrics,
  prev: { follow: boolean; lastScrollTop: number },
  windowState: { visibleCount: number; totalMessages: number; windowStep: number }
): ChatScrollTransition {
  const { scrollTop, scrollHeight, clientHeight } = metrics;
  const distance = scrollHeight - scrollTop - clientHeight;
  const follow = nextFollowState(scrollTop, prev.lastScrollTop, distance, prev.follow);
  const shouldPrepend =
    scrollTop < CHAT_PREPEND_TRIGGER_PX && windowState.visibleCount < windowState.totalMessages;
  let nextVisibleCount = windowState.visibleCount;
  let prependAnchor: ChatScrollRestoreAnchor | null = null;
  if (shouldPrepend) {
    nextVisibleCount = Math.min(
      windowState.visibleCount + windowState.windowStep,
      windowState.totalMessages
    );
    prependAnchor = { scrollHeight, scrollTop };
  }
  return { follow, lastScrollTop: scrollTop, nextVisibleCount, prependAnchor };
}

export function computePrependScrollTop(
  anchor: ChatScrollRestoreAnchor,
  nextScrollHeight: number
): number {
  return anchor.scrollTop + (nextScrollHeight - anchor.scrollHeight);
}
