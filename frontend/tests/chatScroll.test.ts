import assert from "node:assert/strict";
import test from "node:test";
import {
  CHAT_FOLLOW_RELATCH_PX,
  CHAT_PREPEND_TRIGGER_PX,
  CHAT_SCROLL_UP_THRESHOLD_PX,
  computePrependScrollTop,
  evaluateChatScroll,
  shouldDisengageFollowOnWheel,
} from "../src/lib/chatScroll";

function makeMetrics(distance: number, scrollTop: number, clientHeight = 200) {
  return {
    scrollTop,
    clientHeight,
    scrollHeight: scrollTop + clientHeight + distance,
  };
}

test("chat scroll constants match expected thresholds", () => {
  assert.strictEqual(CHAT_FOLLOW_RELATCH_PX, 120);
  assert.strictEqual(CHAT_SCROLL_UP_THRESHOLD_PX, 4);
  assert.strictEqual(CHAT_PREPEND_TRIGGER_PX, 80);
});

test("shouldDisengageFollowOnWheel covers deltaY and scrollTop boundaries", () => {
  assert.strictEqual(shouldDisengageFollowOnWheel(-1, 1), true);
  assert.strictEqual(shouldDisengageFollowOnWheel(-1, 0), false);
  assert.strictEqual(shouldDisengageFollowOnWheel(0, 1), false);
  assert.strictEqual(shouldDisengageFollowOnWheel(0, 0), false);
  assert.strictEqual(shouldDisengageFollowOnWheel(1, 1), false);
  assert.strictEqual(shouldDisengageFollowOnWheel(1, 0), false);
});

test("evaluateChatScroll disengages follow only when scrolling up past threshold", () => {
  const windowState = { visibleCount: 20, totalMessages: 20, windowStep: 10 };
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(5, 195), { follow: true, lastScrollTop: 196 }, windowState),
    { follow: false, lastScrollTop: 195, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(4, 196), { follow: true, lastScrollTop: 197 }, windowState),
    { follow: true, lastScrollTop: 196, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(4, 196), { follow: false, lastScrollTop: 197 }, windowState),
    { follow: true, lastScrollTop: 196, nextVisibleCount: 20, prependAnchor: null }
  );
});

test("evaluateChatScroll keeps follow unchanged when scrollTop equals or exceeds lastScrollTop", () => {
  const windowState = { visibleCount: 20, totalMessages: 20, windowStep: 10 };
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(120, 200), { follow: false, lastScrollTop: 200 }, windowState),
    { follow: false, lastScrollTop: 200, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(120, 200), { follow: true, lastScrollTop: 200 }, windowState),
    { follow: true, lastScrollTop: 200, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(5, 205), { follow: true, lastScrollTop: 205 }, windowState),
    { follow: true, lastScrollTop: 205, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(120, 210), { follow: false, lastScrollTop: 205 }, windowState),
    { follow: false, lastScrollTop: 210, nextVisibleCount: 20, prependAnchor: null }
  );
});

test("evaluateChatScroll re-latches follow strictly below CHAT_FOLLOW_RELATCH_PX", () => {
  const windowState = { visibleCount: 20, totalMessages: 20, windowStep: 10 };
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(119, 201), { follow: false, lastScrollTop: 201 }, windowState),
    { follow: true, lastScrollTop: 201, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(119, 210), { follow: false, lastScrollTop: 200 }, windowState),
    { follow: true, lastScrollTop: 210, nextVisibleCount: 20, prependAnchor: null }
  );
  assert.deepStrictEqual(
    evaluateChatScroll(makeMetrics(120, 200), { follow: false, lastScrollTop: 199 }, windowState),
    { follow: false, lastScrollTop: 200, nextVisibleCount: 20, prependAnchor: null }
  );
});

test("evaluateChatScroll triggers prepend at scrollTop 79 vs 80 and caps visible count", () => {
  const below = evaluateChatScroll(
    { scrollTop: 79, scrollHeight: 1000, clientHeight: 400 },
    { follow: false, lastScrollTop: 90 },
    { visibleCount: 20, totalMessages: 50, windowStep: 15 }
  );
  assert.deepStrictEqual(below, {
    follow: false,
    lastScrollTop: 79,
    nextVisibleCount: 35,
    prependAnchor: { scrollHeight: 1000, scrollTop: 79 },
  });

  const atThreshold = evaluateChatScroll(
    { scrollTop: 80, scrollHeight: 1000, clientHeight: 400 },
    { follow: false, lastScrollTop: 90 },
    { visibleCount: 20, totalMessages: 50, windowStep: 15 }
  );
  assert.deepStrictEqual(atThreshold, {
    follow: false,
    lastScrollTop: 80,
    nextVisibleCount: 20,
    prependAnchor: null,
  });

  const partialCap = evaluateChatScroll(
    { scrollTop: 79, scrollHeight: 900, clientHeight: 300 },
    { follow: false, lastScrollTop: 80 },
    { visibleCount: 45, totalMessages: 50, windowStep: 15 }
  );
  assert.deepStrictEqual(partialCap, {
    follow: false,
    lastScrollTop: 79,
    nextVisibleCount: 50,
    prependAnchor: { scrollHeight: 900, scrollTop: 79 },
  });

  const exhausted = evaluateChatScroll(
    { scrollTop: 0, scrollHeight: 900, clientHeight: 300 },
    { follow: false, lastScrollTop: 10 },
    { visibleCount: 50, totalMessages: 50, windowStep: 15 }
  );
  assert.deepStrictEqual(exhausted, {
    follow: false,
    lastScrollTop: 0,
    nextVisibleCount: 50,
    prependAnchor: null,
  });
});

test("computePrependScrollTop preserves offset by scrollHeight delta", () => {
  assert.strictEqual(computePrependScrollTop({ scrollHeight: 1000, scrollTop: 79 }, 1450), 529);
  assert.strictEqual(computePrependScrollTop({ scrollHeight: 1000, scrollTop: 79 }, 1000), 79);
  assert.strictEqual(computePrependScrollTop({ scrollHeight: 1200, scrollTop: 250 }, 900), -50);
  assert.strictEqual(computePrependScrollTop({ scrollHeight: 500, scrollTop: 0 }, 800), 300);
});
