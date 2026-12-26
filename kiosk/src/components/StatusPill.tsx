import { useNow } from '@/hooks/useNow';
import { minutesSinceMatch } from '@/lib/lastMatch';
import type { IdentifyState, NowPlaying, Source } from '@/types';

interface Props {
  data: NowPlaying;
  identifyState: IdentifyState;
  /** When provided, the pill renders as a button with a trailing
      "Something wrong?" segment and becomes the picker entry point. */
  onTap?: () => void;
}

interface PillContent {
  label: string;
  sub: string;
  dot: string; /* CSS color */
  pulse: boolean;
}

const SOURCE_LABELS: Record<Source, string> = {
  vinyl: 'VINYL',
  streaming: 'STREAMING',
  radio: 'RADIO',
  airplay: 'AIRPLAY',
  tv: 'TV',
  unknown: '—',
};

function sourceLabelFor(source: Source): string {
  return SOURCE_LABELS[source];
}

/**
 * Map the identify state to what the pill says.
 *
 * Anatomy (per design Surface 4): dot (color = across-the-room read)
 * + source label · state qualifier + separator + mono sub (up-close).
 * The `awaiting-confirm` state expands the label to
 * `<SRC> · BEST GUESS` so the across-the-room read makes the wait
 * intent legible without the user needing to look at the sub.
 *
 * Per design decision: ONLY `awaiting-confirm` pulses. Every other
 * state holds steady so the kiosk reads as calm from across the
 * room.
 */
type StateEntry = {
  sub: string;
  dot: string;
  pulse: boolean;
  /** When set, suffix this onto the source-derived label
      (e.g. `VINYL` + ` · BEST GUESS`). */
  labelSuffix?: string;
};

const STATE_LOOKUP: Record<IdentifyState, StateEntry> = {
  'confirmed-shazam': {
    sub: 'Shazam · matched',
    dot: 'var(--dot-ok)',
    pulse: false,
  },
  'confirmed-local': {
    sub: 'Fingerprint · remembered',
    dot: 'var(--dot-ok)',
    pulse: false,
  },
  'awaiting-confirm': {
    // Why: the inline confirm card below TrackInfo carries the affordance
    // and the title. A pill sub here would just duplicate what the card
    // already shows; the dot + label is enough to communicate state.
    sub: '',
    dot: 'var(--dot-wait)',
    pulse: true,
    labelSuffix: ' · BEST GUESS',
  },
  'identifying': {
    sub: 'identifying…',
    dot: 'var(--dot-wait)',
    pulse: true,
  },
  'picked': {
    sub: 'Picked by you',
    dot: 'var(--dot-user)',
    pulse: false,
  },
  'out-of-date': {
    sub: '', // says how long ago; see `outOfDateSub`
    dot: 'var(--dot-wait)',
    pulse: false,
  },
  'needs-id': {
    sub: 'Unknown · help identify',
    dot: 'var(--dot-idle)',
    pulse: false,
  },
};

function outOfDateSub(data: Pick<NowPlaying, 'last_recognized_at'>, nowMs: number): string {
  const minutes = minutesSinceMatch(data, nowMs);
  return minutes === null ? 'Nothing recognized yet' : `Last matched ${minutes} min ago`;
}

// Exported for unit-testing the state-to-content table without
// React-render dependencies. Consumers should prefer rendering
// `<StatusPill />` directly.
export function pillContent(
  data: Pick<NowPlaying, 'source' | 'last_recognized_at'>,
  identifyState: IdentifyState,
  nowMs: number,
): PillContent {
  const { source } = data;
  const entry = STATE_LOOKUP[identifyState];
  const label = `${sourceLabelFor(source)}${entry.labelSuffix ?? ''}`;
  const said = identifyState === 'out-of-date' ? outOfDateSub(data, nowMs) : entry.sub;
  // For non-vinyl sources, suppress the vinyl-cascade method label
  // (Shazam/Fingerprint/help identify). The kiosk doesn't
  // run the cascade for AirPlay or streaming — Sonos provides the
  // metadata directly, so claiming "Shazam · matched" is misleading.
  // Vinyl keeps the full label.
  const sub = source === 'vinyl' ? said : '';
  return { label, sub, dot: entry.dot, pulse: entry.pulse };
}

/**
 * Unified source-and-confidence chip.
 *
 * Position: anchored by the parent (`StatusOverlay` puts it at
 * top:32, right:40 of the stage). Pill itself is intrinsically
 * sized.
 *
 * See docs/features/confirmed-fingerprint-coverage/design-output/
 * README.md § "Surface 4 — Unified StatusPill".
 */
export function StatusPill({ data, identifyState, onTap }: Props) {
  const nowMs = useNow(identifyState === 'out-of-date');
  const content = pillContent(data, identifyState, nowMs);
  const isInteractive = typeof onTap === 'function';
  const className =
    'flex min-h-[44px] items-center gap-3 rounded-full px-4 py-2 backdrop-blur-md text-left' +
    (isInteractive
      ? ' transition hover:bg-white/5 hover:ring-white/30'
      : '');
  const body = (
    <>
      <span
        className="h-2 w-2 rounded-full"
        style={{
          backgroundColor: content.dot,
          boxShadow: `0 0 12px ${content.dot}`,
          animation: content.pulse ? 'statusPulse 1.6s ease-out infinite' : 'none',
        }}
      />
      <span
        className="font-mono text-[11px] uppercase tracking-[0.3em]"
        style={{ color: 'var(--text-body)' }}
      >
        {content.label}
      </span>
      {content.sub && (
        <>
          <Divider />
          <span
            className="font-mono text-[10px] tracking-[0.15em]"
            style={{ color: 'var(--text-secondary)' }}
          >
            {content.sub}
          </span>
        </>
      )}
      {isInteractive && (
        <>
          <Divider />
          <span
            className="font-mono text-[10px] tracking-[0.15em]"
            style={{ color: 'var(--text-tertiary)' }}
          >
            Something wrong?
          </span>
        </>
      )}
    </>
  );
  const baseStyle = {
    background: 'rgba(0,0,0,0.35)',
    border: '1px solid var(--text-hairline)',
  } as const;
  if (isInteractive) {
    return (
      <button
        type="button"
        onClick={onTap}
        data-testid="status-pill"
        data-state={identifyState}
        aria-label="Something wrong?"
        className={className}
        style={baseStyle}
      >
        {body}
      </button>
    );
  }
  return (
    <div
      data-testid="status-pill"
      data-state={identifyState}
      className={className}
      style={baseStyle}
    >
      {body}
    </div>
  );
}

function Divider() {
  return (
    <span
      aria-hidden="true"
      style={{ color: 'var(--text-quaternary)' }}
      className="font-mono text-[10px]"
    >
      │
    </span>
  );
}

