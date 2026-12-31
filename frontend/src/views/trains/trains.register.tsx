import { lazy } from 'react';
import { registerView } from '../registry';

const TrainsView = lazy(() =>
  import('./TrainsView').then((m) => ({ default: m.TrainsView })),
);

registerView({
  id: 'trains',
  label: 'Trains & Patcher',
  group: 'logistics',
  order: 30,
  icon: 'trains',
  component: TrainsView,
});
