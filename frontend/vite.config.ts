import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

function manualChunks(id: string): string | undefined {
  if (id.includes('vite/preload-helper')) {
    return 'vendor-react';
  }
  if (!id.includes('node_modules')) return undefined;
  const normalized = id.replace(/\\/g, '/');
  const pkgPath = normalized.split('node_modules/').pop() ?? '';

  if (
    pkgPath.startsWith('react/') ||
    pkgPath.startsWith('react-dom/') ||
    pkgPath.startsWith('scheduler/') ||
    pkgPath.startsWith('zustand/') ||
    pkgPath.startsWith('use-sync-external-store/')
  ) {
    return 'vendor-react';
  }
  if (pkgPath.startsWith('three/')) {
    return 'vendor-three';
  }
  if (
    pkgPath.startsWith('@react-three/') ||
    pkgPath.startsWith('three-stdlib/') ||
    pkgPath.startsWith('troika-') ||
    pkgPath.startsWith('suspend-react/') ||
    pkgPath.startsWith('maath/') ||
    pkgPath.startsWith('its-fine/') ||
    pkgPath.startsWith('react-reconciler/')
  ) {
    return 'vendor-r3f';
  }
  if (pkgPath.startsWith('@xyflow/') || pkgPath.startsWith('d3-')) {
    return 'vendor-xyflow';
  }
  if (pkgPath.startsWith('@dnd-kit/')) {
    return 'vendor-dnd';
  }
  if (pkgPath.startsWith('lucide-react/')) {
    return 'vendor-icons';
  }
  return undefined;
}

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  build: {
    chunkSizeWarningLimit: 850,
    rollupOptions: {
      output: {
        manualChunks,
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
});
