import { describe, expect, it } from 'vitest';
import { inlineErrorCaption } from './inlineErrorHelpers';

describe('inlineErrorCaption', () => {
  it.each([
    ['bad-request', "! that didn't work"],
    ['unknown-record', "! that record isn't in your collection"],
    ['unknown-track', "! that track isn't on this record"],
    ['unknown-correction', '! nothing to undo'],
    ['nothing-to-undo', '! nothing to undo'],
    ['already-undone', '! already undone'],
    ['not-a-record', '! only while a record is playing'],
    ['not-ready', '! still starting up — try again'],
    ['timeout', "! couldn't reach the kiosk"],
    ['network', "! couldn't reach the kiosk"],
    ['unknown', "! that didn't work"],
    ['some-future-word', "! that didn't work"],
  ])('%s', (reason, caption) => {
    expect(inlineErrorCaption(reason)).toBe(caption);
  });
});
