import { lazy, type ComponentType } from 'react';
import { getModalSlotComponent, registerModalSlot } from '../components/ModalSlots';

// Auto-discover all feature view and modal registrations (*.register.ts / *.register.tsx).
// Keeping eager glob discovery in this entry-only module (imported solely by main.tsx)
// avoids circular ES module initialization with views/registry.ts and components/ModalSlots.tsx.
// Heavy views and modals are loaded via React.lazy inside their registrations so initial
// page load stays fast and every emitted bundle chunk stays well below 1 MB.
import.meta.glob('./**/*.register.{ts,tsx}', { eager: true });

type ModalComponentModule = {
  default?: ComponentType;
  Factory3DModal?: ComponentType;
  PatchReviewModal?: ComponentType;
};

const discovered3DModules = import.meta.glob<ModalComponentModule>(
  './**/Factory3DModal.tsx',
);
const discoveredPatchModules = import.meta.glob<ModalComponentModule>(
  './**/PatchReviewModal.tsx',
);

function createLazyModalComponent(
  loaders: Record<string, () => Promise<ModalComponentModule>>,
  namedExport: 'Factory3DModal' | 'PatchReviewModal',
): ComponentType | null {
  const firstLoader = Object.values(loaders)[0];
  if (!firstLoader) return null;
  return lazy(async () => {
    const mod = await firstLoader();
    const candidate = mod.default ?? mod[namedExport];
    if (!candidate) {
      throw new Error(`Modal module does not export ${namedExport}`);
    }
    return { default: candidate };
  });
}

if (!getModalSlotComponent('factory3d')) {
  const factory3DModal = createLazyModalComponent(discovered3DModules, 'Factory3DModal');
  if (factory3DModal) {
    registerModalSlot('factory3d', factory3DModal);
  }
}

if (!getModalSlotComponent('patchReview')) {
  const patchReviewModal = createLazyModalComponent(discoveredPatchModules, 'PatchReviewModal');
  if (patchReviewModal) {
    registerModalSlot('patchReview', patchReviewModal);
  }
}
