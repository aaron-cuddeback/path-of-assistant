export interface DismissalState {
  hasLightbox: boolean;
  hasPinnedPassive: boolean;
  planCanBeClosed: boolean;
  defaultPrevented: boolean;
  key: string;
  isEditableTarget: boolean;
}

export type DismissalTarget = "lightbox" | "pinned_passive" | "passive_plan" | "none";

export function hasActiveDismissalLayer(
  state: Pick<DismissalState, "hasLightbox" | "hasPinnedPassive" | "planCanBeClosed">
): boolean {
  return state.hasLightbox || state.hasPinnedPassive || state.planCanBeClosed;
}

function resolveNonLightboxDismissal(state: DismissalState): DismissalTarget {
  if (state.defaultPrevented) {
    return "none";
  }
  if (state.hasPinnedPassive) {
    return "pinned_passive";
  }
  if (state.planCanBeClosed && !state.isEditableTarget) {
    return "passive_plan";
  }
  return "none";
}

export function resolveEscapeDismissal(state: DismissalState): DismissalTarget {
  if (state.key !== "Escape") {
    return "none";
  }
  if (state.hasLightbox) {
    return "lightbox";
  }
  return resolveNonLightboxDismissal(state);
}
