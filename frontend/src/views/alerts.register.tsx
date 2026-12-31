import { AlertCenter } from '../components/AlertCenter';
import { registerModalSlot } from '../components/ModalSlots';

// Register AlertCenter into the shell's global drawer slot (auto-imported by views/discover.ts).
registerModalSlot('alertCenter', AlertCenter);
