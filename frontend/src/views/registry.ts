import type { ComponentType } from 'react';

export type ViewGroup = 'workbench' | 'logistics' | 'observability' | 'system';

export type ViewId =
  | 'map'
  | 'macro'
  | 'trains'
  | 'signals'
  | 'balance'
  | 'power'
  | 'history'
  | 'resources'
  | 'plan'
  | 'settings';

export interface ViewDefinition {
  id: ViewId;
  label: string;
  group: ViewGroup;
  order: number;
  icon?: string;
  component: ComponentType;
}

const registry = new Map<ViewId, ViewDefinition>();

export function registerView(def: ViewDefinition): void {
  registry.set(def.id, def);
}

export function getRegisteredViews(): ViewDefinition[] {
  return Array.from(registry.values()).sort((a, b) => a.order - b.order);
}

export function getViewById(id: ViewId): ViewDefinition | undefined {
  return registry.get(id);
}

// Auto-discover any feature view registration files (*.register.ts / *.register.tsx)
// so Wave 1 and Wave 2 workers register their views without touching App.tsx or registry.ts.
import.meta.glob('./**/*.register.{ts,tsx}', { eager: true });
