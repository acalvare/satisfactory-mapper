import { lazy } from 'react';
import { registerView } from '../registry';

const MacroLogisticsView = lazy(() =>
  import('./MacroLogisticsView').then((m) => ({ default: m.MacroLogisticsView })),
);

registerView({
  id: 'macro',
  label: 'Macro Graph',
  group: 'logistics',
  order: 20,
  icon: 'macro',
  component: MacroLogisticsView,
});
