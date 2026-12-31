import { registerView } from '../registry';
import { MacroLogisticsView } from './MacroLogisticsView';

registerView({
  id: 'macro',
  label: 'Macro Graph',
  group: 'logistics',
  order: 20,
  icon: 'macro',
  component: MacroLogisticsView,
});
