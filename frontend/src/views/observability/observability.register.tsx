import { registerView } from '../registry';
import { BalanceSheetView } from './BalanceSheetView';
import { HistoryDiffView } from './HistoryDiffView';
import { PlanCompareView } from './PlanCompareView';
import { PowerGridView } from './PowerGridView';
import { ResourcesView } from './ResourcesView';
import { SettingsView } from './SettingsView';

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
