import { Layout } from './components/Layout';
import { ModalSlotHost } from './components/ModalSlots';
import { useAppStore } from './store';
import { getRegisteredViews, getViewById } from './views/registry';

export default function App() {
  const activeView = useAppStore((s) => s.activeView);
  const views = getRegisteredViews();
  const current = getViewById(activeView) ?? views[0];

  return (
    <>
      <Layout>
        {current ? (
          <current.component />
        ) : (
          <div className="flex h-full items-center justify-center p-8 font-mono text-xs text-slate-400">
            No views registered in frontend/src/views/registry.ts.
          </div>
        )}
      </Layout>
      <ModalSlotHost />
    </>
  );
}
