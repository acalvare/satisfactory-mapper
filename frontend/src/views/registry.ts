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
