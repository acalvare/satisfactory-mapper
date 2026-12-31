import { useAppStore } from './store';
import { getRegisteredViews, getViewById } from './views/registry';

export default function App() {
  const activeView = useAppStore((s) => s.activeView);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const views = getRegisteredViews();
  const current = getViewById(activeView) ?? views[0];

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      <header className="border-b border-slate-800 px-4 py-3 flex items-center justify-between">
        <span className="font-mono text-sm font-semibold tracking-wider text-amber-400">
          SATISFACTORY MAPPER
        </span>
        <nav className="flex gap-2">
          {views.map((v) => (
            <button
              key={v.id}
              type="button"
              onClick={() => setActiveView(v.id)}
              className={`px-3 py-1 rounded text-xs font-mono ${
                current?.id === v.id
                  ? 'bg-amber-500/20 text-amber-300 border border-amber-500/40'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              {v.label}
            </button>
          ))}
        </nav>
      </header>
      <main className="flex-1 p-6">
        {current ? (
          <current.component />
        ) : (
          <div className="text-sm font-mono text-slate-400">
            Wave 0 foundation ready. Register views in frontend/src/views/.
          </div>
        )}
      </main>
    </div>
  );
}
