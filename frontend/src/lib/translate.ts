/**
 * Translation without React, for lib code and for English texts made by the server.
 * Components use `useI18n()`, which keeps the language here in step with the page.
 */
import { LANG_ORDER, MESSAGES, SERVER_MESSAGES } from "./messages";

export type MessageKey = keyof typeof MESSAGES;
export type Vars = Record<string, string | number>;
/** Translates one line of game text (a mod), see `useLocalizedGameTexts`. */
export type Localize = (line: string) => string;

let column = 0;

export function setTranslateLanguage(lang: string): void {
  column = Math.max(0, (LANG_ORDER as readonly string[]).indexOf(lang));
}

export function fill(template: string, vars?: Vars): string {
  if (!vars) return template;
  return template.replace(/\{(\w+)\}/g, (all, name: string) =>
    vars[name] !== undefined ? String(vars[name]) : all
  );
}

export function isMessageKey(key: string): key is MessageKey {
  return Object.prototype.hasOwnProperty.call(MESSAGES, key);
}

export function translate(key: MessageKey, vars?: Vars): string {
  return fill(MESSAGES[key][column], vars);
}

interface Pattern {
  row: readonly string[];
  names: string[];
  regex: RegExp;
}

const exactRows = new Map<string, readonly string[]>();
const patterns: Pattern[] = [];
const NUMBER_VARS = new Set(["n", "max", "tier", "best", "pct"]);
/** Placeholders that hold a server text of their own. */
const NESTED_VARS = new Set(["slot", "element"]);

for (const row of Object.values(SERVER_MESSAGES) as (readonly string[])[]) {
  const english = row[0];
  if (!english.includes("{")) {
    exactRows.set(english, row);
    continue;
  }
  const names: string[] = [];
  const source = english
    .split(/(\{\w+\})/)
    .map((part) => {
      if (!/^\{\w+\}$/.test(part)) return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const name = part.slice(1, -1);
      names.push(name);
      return NUMBER_VARS.has(name) ? "([\\d.,]+)" : "(.+?)";
    })
    .join("");
  patterns.push({ row, names, regex: new RegExp(`^${source}$`, "s") });
}
// The most specific text first: "... can be worn from then on. The best upgrade ..." before
// the shorter "... can be worn from then on."
patterns.sort((a, b) => b.row[0].length - a.row[0].length);

function matchServerText(text: string, localize?: Localize): string | null {
  const exact = exactRows.get(text);
  if (exact) return exact[column];
  for (const { row, names, regex } of patterns) {
    const match = regex.exec(text);
    if (!match) continue;
    const vars: Vars = {};
    names.forEach((name, i) => {
      const value = match[i + 1];
      if (NESTED_VARS.has(name)) vars[name] = serverText(value);
      else if (name === "slots") vars[name] = value.split(", ").map((s) => serverText(s)).join(", ");
      else if (name === "line") vars[name] = localize ? localize(value) : value;
      else vars[name] = value;
    });
    return fill(row[column], vars);
  }
  return null;
}

/** An English text from the server in the UI language; unknown texts come back unchanged. */
export function serverText(text: string, localize?: Localize): string {
  if (column === 0 || !text) return text;
  return matchServerText(text.trim(), localize) ?? text;
}

const STAT_LABELS: Record<string, string> = {
  armour: "Armour",
  evasion_rating: "Evasion Rating",
  evasion: "Evasion Rating",
  energy_shield: "Energy Shield",
  max_es: "Energy Shield",
  block_chance: "Block Chance",
  spirit: "Spirit",
  max_life: "Life",
  max_mana: "Mana",
  movement_speed: "Move speed",
};

/** A stat key of the item parser ("evasion_rating") as a label. */
export function statLabel(key: string): string {
  return serverText(STAT_LABELS[key] ?? key.replace(/_/g, " "));
}

/**
 * What to show for a failed call: the server's own message when there is one, translated, or
 * the general text with the untranslated detail after it.
 */
export function errorText(key: MessageKey, error?: unknown): string {
  const detail = (error instanceof Error ? error.message : typeof error === "string" ? error : "").trim();
  const general = translate(key);
  if (!detail || detail === general) return general;
  if (/^(failed to fetch|load failed|networkerror)/i.test(detail)) return translate("err.server");
  if (column === 0) return detail;
  const known = matchServerText(detail);
  if (known) return known;
  // Already translated further down, by lib code that used translate() itself
  if (!/^[\x00-\x7F]*$/.test(detail) || translatedMessages().has(detail)) return detail;
  return `${general} (${detail})`;
}

let translatedCache: { column: number; texts: Set<string> } | null = null;
function translatedMessages(): Set<string> {
  if (!translatedCache || translatedCache.column !== column) {
    translatedCache = {
      column,
      texts: new Set((Object.values(MESSAGES) as (readonly string[])[]).map((row) => row[column])),
    };
  }
  return translatedCache.texts;
}
