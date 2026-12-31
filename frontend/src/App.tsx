import { Suspense } from 'react';
import { Layout } from './components/Layout';
import { ModalSlotHost } from './components/ModalSlots';
import { useAppStore } from './store';
import { getRegisteredViews, getViewById } from './views/registry';

function ViewLoadingFallback({ label }: { label: string }) {
  return (
    <div className="flex h-full min-h-[240px] flex-col items-center justify-center gap-3 p-8 text-center">
      <div className="h-6 w-6 animate-spin rounded-full border-2 border-amber-500/30 border-t-amber-400" />
      <div className="font-mono text-xs text-slate-400">Loading {label}...</div>
    </div>
  );
}

export default function App() {
  const activeView = useAppStore((s) => s.activeView);
  const views = getRegisteredViews();
  const current = getViewById(activeView) ?? views[0];

  return (
    <>
      <Layout>
        {current ? (
          <Suspense fallback={<ViewLoadingFallback label={current.label} />}>
            <current.component />
          </Suspense>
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
