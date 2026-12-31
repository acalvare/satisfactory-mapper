import { registerView } from '../registry';
import { TrainsView } from './TrainsView';

registerView({
  id: 'trains',
  label: 'Trains & Patcher',
  group: 'logistics',
  order: 30,
  icon: 'trains',
  component: TrainsView,
});
