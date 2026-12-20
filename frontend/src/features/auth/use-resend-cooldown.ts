import { useCallback, useEffect, useState } from "react";

export function useResendCooldown() {
  const [deadline, setDeadline] = useState(0);
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    if (deadline <= Date.now()) return;
    const timer = window.setInterval(() => {
      const current = Date.now();
      setNow(current);
      if (current >= deadline) window.clearInterval(timer);
    }, 250);
    return () => { window.clearInterval(timer); };
  }, [deadline]);

  const startCooldown = useCallback((seconds: number) => {
    const current = Date.now();
    setNow(current);
    setDeadline(current + Math.max(0, Math.ceil(seconds)) * 1000);
  }, []);

  return [Math.max(0, Math.ceil((deadline - now) / 1000)), startCooldown] as const;
}
