import { lazy } from 'react';
import { registerView } from '../registry';

const RailSignalsView = lazy(() =>
  import('./RailSignalsView').then((m) => ({ default: m.RailSignalsView })),
);

registerView({
  id: 'signals',
  label: 'Rail Signals',
  group: 'logistics',
  order: 40,
  icon: 'signals',
  component: RailSignalsView,
});
