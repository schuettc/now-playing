import { useCallback } from 'react';
import { useIdentifyContext } from '@/hooks/identifyContext';
import type { UseIdentifyState } from '@/hooks/useIdentifyState';
import { sayPlaying, type CorrectResult } from '@/lib/correct';
import { track as telemetryTrack } from '@/lib/telemetry';
import { useStore } from '@/store/useStore';

type PinEntry = 'guess' | 'tracklist';

export interface PinTrackArgs {
  release_id: number;
  track_position: string;
  entry: PinEntry;
}

function reportFailure(reason: string, entry: PinEntry): void {
  if (reason === 'timeout') {
    telemetryTrack('identify_pin_timeout', { entry });
  } else {
    telemetryTrack('identify_pin_4xx', { reason, entry });
  }
}

type TapActions = Pick<UseIdentifyState, 'tap' | 'clearTap'>;

// Shared by every caller of the hook (each tracklist row and the guess
// card has its own), so "latest" means the latest tap anywhere.
let latestRequestId = 0;

/** What a tap on a track does; see the hook. */
export async function pinTrackWith(
  identify: TapActions,
  { release_id, track_position, entry }: PinTrackArgs,
): Promise<CorrectResult> {
  const myRequestId = ++latestRequestId;
  identify.tap(release_id, track_position);
  useStore.getState().pulseLearningChip();
  const result = await sayPlaying(release_id, track_position);
  if (!result.ok) {
    reportFailure(result.reason, entry);
    // A newer tap may already have moved on.
    if (latestRequestId === myRequestId) {
      identify.clearTap();
      useStore.getState().setPinErrorReason(result.reason);
    }
  }
  return result;
}

/**
 * Returns `pinTrack`: light the tapped row, show the learning chip and tell
 * the server. The feed answers with the pick. A refusal puts the row back
 * and shows why in `InlineError`, unless a newer tap has been made.
 */
export function usePinTrack(): (args: PinTrackArgs) => Promise<CorrectResult> {
  const identify = useIdentifyContext();
  return useCallback((args: PinTrackArgs) => pinTrackWith(identify, args), [identify]);
}
