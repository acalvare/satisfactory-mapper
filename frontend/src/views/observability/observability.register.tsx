import { lazy } from 'react';
import { registerView } from '../registry';

const BalanceSheetView = lazy(() =>
  import('./BalanceSheetView').then((m) => ({ default: m.BalanceSheetView })),
);
const PowerGridView = lazy(() =>
  import('./PowerGridView').then((m) => ({ default: m.PowerGridView })),
);
const HistoryDiffView = lazy(() =>
  import('./HistoryDiffView').then((m) => ({ default: m.HistoryDiffView })),
);
const ResourcesView = lazy(() =>
  import('./ResourcesView').then((m) => ({ default: m.ResourcesView })),
);
const PlanCompareView = lazy(() =>
  import('./PlanCompareView').then((m) => ({ default: m.PlanCompareView })),
);
const SettingsView = lazy(() =>
  import('./SettingsView').then((m) => ({ default: m.SettingsView })),
);

registerView({
  id: 'balance',
  label: 'Item Balance',
  group: 'observability',
  order: 50,
  icon: 'balance',
  component: BalanceSheetView,
});

registerView({
  id: 'power',
  label: 'Power Grid',
  group: 'observability',
  order: 60,
  icon: 'power',
  component: PowerGridView,
});

registerView({
  id: 'history',
  label: 'History & Diff',
  group: 'observability',
  order: 70,
  icon: 'history',
  component: HistoryDiffView,
});

registerView({
  id: 'resources',
  label: 'Resources',
  group: 'observability',
  order: 80,
  icon: 'resources',
  component: ResourcesView,
});

registerView({
  id: 'plan',
  label: 'Plan Compare',
  group: 'observability',
  order: 90,
  icon: 'plan',
  component: PlanCompareView,
});

registerView({
  id: 'settings',
  label: 'Settings',
  group: 'system',
  order: 100,
  icon: 'settings',
  component: SettingsView,
});
