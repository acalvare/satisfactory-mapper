import { lazy } from 'react';
import { registerModalSlot } from '../components/ModalSlots';

const AlertCenter = lazy(() =>
  import('../components/AlertCenter').then((m) => ({ default: m.AlertCenter })),
);

// Register AlertCenter into the shell's global drawer slot (auto-imported by views/discover.ts).
registerModalSlot('alertCenter', AlertCenter);
