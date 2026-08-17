/**
 * WakeFlash — fullscreen radial flash in persona color on WakeDetected (§4).
 * Pure CSS/DOM — zero GPU scene cost. Theme crossfade <300ms via CSS vars.
 */
import { useEffect, useState } from "react";
import { useEngine } from "../store/useEngine";

export default function WakeFlash() {
  const wakeFlash = useEngine((s) => s.wakeFlash);
  const rejectTs = useEngine((s) => s.rejectTs);
  const [flashKey, setFlashKey] = useState(0);
  const [rejectKey, setRejectKey] = useState(0);

  useEffect(() => {
    if (wakeFlash) setFlashKey((k) => k + 1);
  }, [wakeFlash]);

  useEffect(() => {
    if (rejectTs) setRejectKey((k) => k + 1);
  }, [rejectTs]);

  return (
    <>
      {flashKey > 0 && (
        <div className="wake-flash" key={flashKey}>
          <div className="ring" />
        </div>
      )}
      {rejectKey > 0 && (
        <div className="reject-flash" key={rejectKey}>
          <div className="hex">⬡ LOCKED ⬡</div>
        </div>
      )}
    </>
  );
}
