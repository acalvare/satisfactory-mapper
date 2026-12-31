import type { ComponentType } from 'react';
import { getModalSlotComponent, registerModalSlot } from '../components/ModalSlots';

// Auto-discover all feature view and modal registrations (*.register.ts / *.register.tsx).
// Keeping eager glob discovery in this entry-only module (imported solely by main.tsx)
// avoids circular ES module initialization with views/registry.ts and components/ModalSlots.tsx.
import.meta.glob('./**/*.register.{ts,tsx}', { eager: true });

type ModalComponentModule = {
  default?: ComponentType;
  Factory3DModal?: ComponentType;
  PatchReviewModal?: ComponentType;
};

const discovered3DModules = import.meta.glob<ModalComponentModule>(
  './**/Factory3DModal.tsx',
  { eager: true },
);
const discoveredPatchModules = import.meta.glob<ModalComponentModule>(
  './**/PatchReviewModal.tsx',
  { eager: true },
);

function pickModalComponent(
  modules: Record<string, ModalComponentModule>,
  namedExport: 'Factory3DModal' | 'PatchReviewModal',
): ComponentType | null {
  for (const mod of Object.values(modules)) {
    const candidate = mod.default ?? mod[namedExport];
    if (candidate) return candidate;
  }
  return null;
}

if (!getModalSlotComponent('factory3d')) {
  const factory3DModal = pickModalComponent(discovered3DModules, 'Factory3DModal');
  if (factory3DModal) {
    registerModalSlot('factory3d', factory3DModal);
  }
}

if (!getModalSlotComponent('patchReview')) {
  const patchReviewModal = pickModalComponent(discoveredPatchModules, 'PatchReviewModal');
  if (patchReviewModal) {
    registerModalSlot('patchReview', patchReviewModal);
  }
}
