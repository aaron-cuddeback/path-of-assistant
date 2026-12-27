/** A drawer hotkey as the native overlay registers it. */
export interface DrawerHotkey {
  vk: number;
  mods: number;
  label: string;
}

export type KeyEventInput = Pick<
  KeyboardEvent,
  "key" | "code" | "keyCode" | "ctrlKey" | "altKey" | "shiftKey"
>;

// Win32 RegisterHotKey modifier flags
const MOD_ALT = 0x1;
const MOD_CONTROL = 0x2;
const MOD_SHIFT = 0x4;
const MODIFIER_KEYS = new Set(["Control", "Alt", "Shift", "Meta", "AltGraph", "CapsLock"]);

const MODIFIER_SPECS = [
  { isActive: (e: KeyEventInput) => e.ctrlKey, flag: MOD_CONTROL, label: "Ctrl" },
  { isActive: (e: KeyEventInput) => e.altKey, flag: MOD_ALT, label: "Alt" },
  { isActive: (e: KeyEventInput) => e.shiftKey, flag: MOD_SHIFT, label: "Shift" },
] as const;

function collectModifiers(e: KeyEventInput): { mods: number; prefixes: string[] } {
  let mods = 0;
  const prefixes: string[] = [];
  for (const spec of MODIFIER_SPECS) {
    if (spec.isActive(e)) {
      mods |= spec.flag;
      prefixes.push(spec.label);
    }
  }
  return { mods, prefixes };
}

function formatKeyName(e: KeyEventInput): string {
  // Shift changes the printed character (Shift+1 = "!"); show the unshifted key instead.
  if (e.shiftKey && /^Digit\d$/.test(e.code)) return e.code.slice(5);
  if (e.key === " ") return "Space";
  return e.key.length === 1 ? e.key.toUpperCase() : e.key;
}

// Turn a keydown into a Win32 hotkey. In WebView2 on Windows, keyCode is the Windows virtual-key code.
export function hotkeyFromEvent(e: KeyEventInput): DrawerHotkey | null {
  if (MODIFIER_KEYS.has(e.key) || !e.keyCode) return null;
  const { mods, prefixes } = collectModifiers(e);
  return {
    vk: e.keyCode,
    mods,
    label: [...prefixes, formatKeyName(e)].join("+"),
  };
}
