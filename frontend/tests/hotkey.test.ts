import assert from "node:assert/strict";
import test from "node:test";
import { hotkeyFromEvent, type KeyEventInput } from "../src/lib/hotkey";

interface KeySpec {
  key: string;
  code?: string;
  keyCode?: number;
  ctrlKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
}

function makeKeyEvent(spec: KeySpec): KeyEventInput {
  return {
    key: spec.key,
    code: spec.code ?? "",
    keyCode: spec.keyCode ?? 65,
    ctrlKey: spec.ctrlKey ?? false,
    altKey: spec.altKey ?? false,
    shiftKey: spec.shiftKey ?? false,
  };
}

test("hotkeyFromEvent rejects standalone modifier keys and zero virtual-key codes", () => {
  for (const modKey of ["Control", "Alt", "Shift", "Meta", "AltGraph", "CapsLock"]) {
    assert.strictEqual(hotkeyFromEvent(makeKeyEvent({ key: modKey, keyCode: 17 })), null);
  }
  assert.strictEqual(hotkeyFromEvent(makeKeyEvent({ key: "a", keyCode: 0 })), null);
});

test("hotkeyFromEvent formats single-character, named, and space keys with Win32 modifier bitmask", () => {
  assert.deepStrictEqual(hotkeyFromEvent(makeKeyEvent({ key: "a", code: "KeyA", keyCode: 65 })), {
    vk: 65,
    mods: 0,
    label: "A",
  });
  assert.deepStrictEqual(
    hotkeyFromEvent(makeKeyEvent({ key: "Escape", code: "Escape", keyCode: 27, altKey: true })),
    { vk: 27, mods: 0x1, label: "Alt+Escape" }
  );
  assert.deepStrictEqual(
    hotkeyFromEvent(
      makeKeyEvent({ key: " ", code: "Space", keyCode: 32, ctrlKey: true, altKey: true, shiftKey: true })
    ),
    { vk: 32, mods: 0x7, label: "Ctrl+Alt+Shift+Space" }
  );
});

test("hotkeyFromEvent unshifts Digit0-Digit9 labels only when Shift is held", () => {
  assert.deepStrictEqual(
    hotkeyFromEvent(makeKeyEvent({ key: "!", code: "Digit1", keyCode: 49, shiftKey: true })),
    { vk: 49, mods: 0x4, label: "Shift+1" }
  );
  assert.deepStrictEqual(
    hotkeyFromEvent(makeKeyEvent({ key: "1", code: "Digit1", keyCode: 49, shiftKey: false })),
    { vk: 49, mods: 0, label: "1" }
  );
  assert.deepStrictEqual(
    hotkeyFromEvent(makeKeyEvent({ key: "k", code: "KeyK", keyCode: 75, ctrlKey: true, shiftKey: true })),
    { vk: 75, mods: 0x6, label: "Ctrl+Shift+K" }
  );
});
