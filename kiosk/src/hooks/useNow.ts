import { useEffect, useState } from 'react';

/** The time, drawn again every `intervalMs` while `ticking`. */
export function useNow(ticking: boolean, intervalMs = 1_000): number {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!ticking) return;
    const id = setInterval(() => tick((n) => n + 1), intervalMs);
    return () => clearInterval(id);
  }, [ticking, intervalMs]);
  return Date.now();
}
