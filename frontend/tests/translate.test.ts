import assert from "node:assert/strict";
import test from "node:test";
import {
  errorText,
  fill,
  isMessageKey,
  serverText,
  setTranslateLanguage,
  statLabel,
  translate,
} from "../src/lib/translate";

test("fill and isMessageKey handle missing vars, zero values, and own-property keys", () => {
  assert.strictEqual(fill("Hello {name}"), "Hello {name}");
  assert.strictEqual(fill("Count: {n}, {unknown}", { n: 0 }), "Count: 0, {unknown}");
  assert.strictEqual(isMessageKey("common.cancel"), true);
  assert.strictEqual(isMessageKey("toString"), false);
  assert.strictEqual(isMessageKey("nonexistent.key"), false);
});

test("setTranslateLanguage switches UI translations and falls back to English for unknown codes", (t) => {
  t.after(() => setTranslateLanguage("en"));

  setTranslateLanguage("tr");
  assert.strictEqual(translate("common.cancel"), "İptal");
  assert.strictEqual(translate("common.remove", { name: "Starforge" }), "Starforge: kaldır");

  setTranslateLanguage("unknown-locale");
  assert.strictEqual(translate("common.cancel"), "Cancel");
});

test("serverText translates exact rows and nested slot/slots/element placeholders", (t) => {
  t.after(() => setTranslateLanguage("en"));

  setTranslateLanguage("en");
  assert.strictEqual(serverText("Helmet"), "Helmet");

  setTranslateLanguage("tr");
  assert.strictEqual(serverText(""), "");
  assert.strictEqual(serverText("  Already up to date.  "), "Zaten güncel.");
  assert.strictEqual(serverText("Main Hand (UPGRADE)"), "Birincil Silah (daha iyi)");
  assert.strictEqual(
    serverText(
      "PoB2 has no Helmet slot for this item in this build (it fits: Left Ring, Right Ring), so no character DPS is shown."
    ),
    "PoB2'de bu build'de bu eşya için Başlık slotu yok (uyan: Sol Yüzük, Sağ Yüzük), bu yüzden karakter DPS'i gösterilmiyor."
  );
  assert.strictEqual(
    serverText("Fire Res drops below cap (75% -> 60%)"),
    "Ateş direnci sınırın altına düşüyor (%75 → %60)"
  );
});

test("serverText prefers longer patterns, applies localize to mod lines, and keeps unknown text", (t) => {
  t.after(() => setTranslateLanguage("en"));
  setTranslateLanguage("tr");

  assert.strictEqual(
    serverText("Wait for level 45 if you can: +50 to maximum Life can be worn from then on."),
    "Bekleyebiliyorsan 45. seviyeyi bekle: +50 to maximum Life o seviyeden itibaren kuşanılabilir."
  );
  assert.strictEqual(
    serverText(
      "Wait for level 45 if you can: +50 to maximum Life can be worn from then on.",
      (line) => `[TR:${line}]`
    ),
    "Bekleyebiliyorsan 45. seviyeyi bekle: [TR:+50 to maximum Life] o seviyeden itibaren kuşanılabilir."
  );
  assert.match(
    serverText(
      "Wait for level 45 if you can: +50 to maximum Life can be worn from then on. The best upgrade here is about 25% bigger then."
    ),
    /%25 daha büyük/
  );
  assert.strictEqual(serverText("Unlisted server sentence"), "Unlisted server sentence");
});

test("statLabel resolves parser aliases and snake_case fallbacks through serverText", (t) => {
  t.after(() => setTranslateLanguage("en"));

  setTranslateLanguage("en");
  assert.strictEqual(statLabel("evasion_rating"), "Evasion Rating");
  assert.strictEqual(statLabel("chaos_damage"), "chaos damage");

  setTranslateLanguage("tr");
  assert.strictEqual(statLabel("evasion_rating"), "Kaçınma Oranı");
  assert.strictEqual(statLabel("movement_speed"), "Hareket hızı");
});

test("errorText handles empty details, network errors, English pass-through, and localized details", (t) => {
  t.after(() => setTranslateLanguage("en"));

  setTranslateLanguage("en");
  const enGeneral = translate("common.cancel");
  assert.strictEqual(errorText("common.cancel"), enGeneral);
  assert.strictEqual(errorText("common.cancel", `  ${enGeneral}  `), enGeneral);
  assert.strictEqual(errorText("common.cancel", new Error("Failed to fetch")), translate("err.server"));
  assert.strictEqual(errorText("common.cancel", new Error("Disk full")), "Disk full");

  setTranslateLanguage("tr");
  assert.strictEqual(errorText("common.cancel", "That session does not exist."), "Böyle bir sohbet yok.");
  assert.strictEqual(errorText("common.cancel", translate("common.reset")), translate("common.reset"));
  assert.strictEqual(errorText("common.cancel", "Özel hata"), "Özel hata");
  assert.strictEqual(errorText("common.cancel", "HTTP 502"), `${translate("common.cancel")} (HTTP 502)`);
});
