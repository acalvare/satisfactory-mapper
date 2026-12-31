import { registerView } from '../registry';
import { RailSignalsView } from './RailSignalsView';

registerView({
  id: 'signals',
  label: 'Rail Signals',
  group: 'logistics',
  order: 40,
  icon: 'signals',
  component: RailSignalsView,
});
