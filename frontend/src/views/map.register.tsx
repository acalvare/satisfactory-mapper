import { MapCanvas } from '../components/MapCanvas';
import { FactoryDrawer } from '../components/FactoryDrawer';
import { registerView } from './registry';

function MapWorkbenchView() {
  return (
    <div className="relative h-full w-full overflow-hidden">
      <MapCanvas />
      <FactoryDrawer />
    </div>
  );
}

registerView({
  id: 'map',
  label: 'World Map',
  group: 'workbench',
  order: 10,
  icon: 'map',
  component: MapWorkbenchView,
});
