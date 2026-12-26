import type { PoBCalculatedStats } from "./api";
import type { useI18n } from "./i18n";

/** A mana pool that lasts longer than this while attacking is no problem in practice. */
const MANA_SECONDS = 20;

/** Mana and Spirit problems PoB2 sees in the build; empty when there are none. */
export function resourceWarnings(
  stats: PoBCalculatedStats,
  t: ReturnType<typeof useI18n>["t"]
): { text: string; detail: string }[] {
  const raw = (key: string) => Number(stats.raw?.[key]) || 0;
  const warnings = [];

  const spirit = stats.defence?.spirit_unreserved ?? 0;
  if (spirit < 0) {
    warnings.push({
      text: t("warn.spirit", { n: Math.round(-spirit) }),
      detail: t("warn.spirit_detail", { n: Math.round(-spirit), sync: t("nav.sync_pob") }),
    });
  }

  const cost = raw("ManaPerSecondCost");
  const gain = raw("ManaRegenRecovery") + raw("ManaLeechGainRate");
  const pool = stats.defence?.mana_unreserved ?? 0;
  if (cost > gain && pool > 0) {
    const seconds = pool / (cost - gain);
    if (seconds < MANA_SECONDS) {
      warnings.push({
        text: t("warn.mana", { n: Math.max(1, Math.round(seconds)) }),
        detail: t("warn.mana_detail", { cost: cost.toFixed(0), gain: gain.toFixed(0) }),
      });
    }
  }
  return warnings;
}
