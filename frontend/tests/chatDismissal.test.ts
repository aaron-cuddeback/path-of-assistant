import assert from "node:assert/strict";
import test from "node:test";
import {
  hasActiveDismissalLayer,
  resolveEscapeDismissal,
  type DismissalState,
} from "../src/lib/chatDismissal";

function makeState(overrides: Partial<DismissalState> = {}): DismissalState {
  return {
    hasLightbox: false,
    hasPinnedPassive: false,
    planCanBeClosed: false,
    defaultPrevented: false,
    key: "Escape",
    isEditableTarget: false,
    ...overrides,
  };
}

test("hasActiveDismissalLayer returns true when any dismissal layer is active", () => {
  assert.strictEqual(
    hasActiveDismissalLayer({ hasLightbox: false, hasPinnedPassive: false, planCanBeClosed: false }),
    false
  );
  assert.strictEqual(
    hasActiveDismissalLayer({ hasLightbox: true, hasPinnedPassive: false, planCanBeClosed: false }),
    true
  );
  assert.strictEqual(
    hasActiveDismissalLayer({ hasLightbox: false, hasPinnedPassive: true, planCanBeClosed: false }),
    true
  );
  assert.strictEqual(
    hasActiveDismissalLayer({ hasLightbox: false, hasPinnedPassive: false, planCanBeClosed: true }),
    true
  );
  assert.strictEqual(
    hasActiveDismissalLayer({ hasLightbox: true, hasPinnedPassive: true, planCanBeClosed: true }),
    true
  );
});

test("resolveEscapeDismissal ignores non-Escape keys even when all layers are active", () => {
  const allActive = {
    hasLightbox: true,
    hasPinnedPassive: true,
    planCanBeClosed: true,
  };
  assert.strictEqual(resolveEscapeDismissal(makeState({ ...allActive, key: "Enter" })), "none");
  assert.strictEqual(resolveEscapeDismissal(makeState({ ...allActive, key: "escape" })), "none");
  assert.strictEqual(resolveEscapeDismissal(makeState({ ...allActive, key: "" })), "none");
});

test("resolveEscapeDismissal prioritizes lightbox even when defaultPrevented is true", () => {
  assert.strictEqual(
    resolveEscapeDismissal(
      makeState({
        hasLightbox: true,
        hasPinnedPassive: true,
        planCanBeClosed: true,
        defaultPrevented: true,
        isEditableTarget: true,
      })
    ),
    "lightbox"
  );
  assert.strictEqual(
    resolveEscapeDismissal(makeState({ hasLightbox: true, defaultPrevented: false })),
    "lightbox"
  );
});

test("resolveEscapeDismissal honors defaultPrevented for pinned passive and passive plan", () => {
  assert.strictEqual(
    resolveEscapeDismissal(
      makeState({ hasPinnedPassive: true, planCanBeClosed: true, defaultPrevented: true })
    ),
    "none"
  );
  assert.strictEqual(
    resolveEscapeDismissal(makeState({ planCanBeClosed: true, defaultPrevented: true })),
    "none"
  );
  assert.strictEqual(
    resolveEscapeDismissal(makeState({ defaultPrevented: true })),
    "none"
  );
});

test("resolveEscapeDismissal handles pinned passive and passive plan with editable targets", () => {
  assert.strictEqual(
    resolveEscapeDismissal(
      makeState({ hasPinnedPassive: true, planCanBeClosed: true, isEditableTarget: true })
    ),
    "pinned_passive"
  );
  assert.strictEqual(
    resolveEscapeDismissal(
      makeState({ hasPinnedPassive: true, planCanBeClosed: true, isEditableTarget: false })
    ),
    "pinned_passive"
  );
  assert.strictEqual(
    resolveEscapeDismissal(makeState({ planCanBeClosed: true, isEditableTarget: false })),
    "passive_plan"
  );
  assert.strictEqual(
    resolveEscapeDismissal(makeState({ planCanBeClosed: true, isEditableTarget: true })),
    "none"
  );
  assert.strictEqual(resolveEscapeDismissal(makeState()), "none");
});
