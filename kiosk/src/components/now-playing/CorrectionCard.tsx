import { useState, type ReactNode } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { useLocation } from 'wouter';
import { TapButton } from '@/components/touch/TapButton';
import { useNow } from '@/hooks/useNow';
import { undo } from '@/lib/correct';
import { MOTION } from '@/lib/motion';
import { useStore } from '@/store/useStore';
import type { NowPlaying } from '@/types';
import { cardFor, type Card } from './correctionCardState';

const LOOKS: Record<Exclude<Card['kind'], 'picked'>, { background: string; border: string; dot: string }> = {
  undone: {
    background: 'rgba(0,0,0,0.28)',
    border: '1px solid rgba(255,255,255,0.14)',
    dot: 'var(--text-secondary)',
  },
  'out-of-date': {
    background: 'var(--sem-warn-tint)',
    border: '1px solid var(--sem-warn-edge)',
    dot: 'var(--dot-wait)',
  },
};

function outOfDateText(minutes: number | null): string {
  if (minutes === null) return 'Nothing recognized yet.';
  const ago = minutes === 1 ? '1 minute' : `${minutes} minutes`;
  return `Nothing recognized for ${ago}.`;
}

function Heading({ dot, children }: { dot: string; children: ReactNode }) {
  return (
    <span className="block text-[22px] font-semibold text-white">
      <i
        className="mr-3 inline-block h-[9px] w-[9px] rounded-full"
        style={{ background: dot, verticalAlign: 3 }}
      />
      {children}
    </span>
  );
}

function Body({ children }: { children: ReactNode }) {
  return (
    <div className="mt-2 text-[20px] leading-[1.4]" style={{ color: 'var(--text-body)' }}>
      {children}
    </div>
  );
}

interface ViewProps {
  card: Card;
  /** An undo is on its way. */
  busy: boolean;
  onUndo: (id: number) => void;
  onAsk: () => void;
}

export function CorrectionCardView({ card, busy, onUndo, onAsk }: ViewProps) {
  if (card.kind === 'picked') {
    return (
      <div data-testid="correction-card" data-card={card.kind}>
        <TapButton
          intent="ghost"
          className="w-full"
          style={{ borderColor: 'rgba(255,255,255,0.28)', background: 'rgba(0,0,0,0.28)' }}
          disabled={busy}
          onClick={() => onUndo(card.id)}
        >
          Undo
        </TapButton>
      </div>
    );
  }
  const { dot, ...frame } = LOOKS[card.kind];
  return (
    <div
      data-testid="correction-card"
      data-card={card.kind}
      className="w-full overflow-hidden rounded-[14px] px-5 pb-5 pt-4 backdrop-blur-md"
      style={frame}
    >
      {card.kind === 'undone' && <Heading dot={dot}>Undone</Heading>}
      {card.kind === 'out-of-date' && (
        <>
          <Heading dot={dot}>May be out of date</Heading>
          <Body>{outOfDateText(card.minutes)}</Body>
          <TapButton intent="primary" className="mt-4 w-full" onClick={onAsk}>
            What’s playing?
          </TapButton>
        </>
      )}
    </div>
  );
}

/**
 * Undo while a pick holds, that it was undone, or that the screen may be out of
 * date: one at a time (see `cardFor`), at the bottom of the left
 * column, level with the bottom of the cover whatever is above it.
 */
export function CorrectionCard({ data, guessShown }: { data: NowPlaying; guessShown: boolean }) {
  const [, navigate] = useLocation();
  const [busy, setBusy] = useState(false);
  const undoneId = useStore((s) => s.undoneId);
  const nowMs = useNow(data.out_of_date);
  const card = cardFor(data, { guessShown, undoneId, nowMs });

  const onUndo = async (id: number) => {
    setBusy(true);
    const result = await undo(id);
    setBusy(false);
    const { showUndone, setPinErrorReason } = useStore.getState();
    if (result.ok) showUndone(id);
    else setPinErrorReason(result.reason);
  };
  // The record's own tracks when it is known, else the search.
  const onAsk = () =>
    navigate(data.release_id != null ? '/identify?from=admin&scope=track' : '/identify?from=admin');

  return (
    <AnimatePresence>
      {card && (
        <motion.div
          key={card.kind}
          className="absolute inset-x-0 bottom-0"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: MOTION.chipIn, ease: 'easeOut' }}
        >
          <CorrectionCardView card={card} busy={busy} onUndo={onUndo} onAsk={onAsk} />
        </motion.div>
      )}
    </AnimatePresence>
  );
}
