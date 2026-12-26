const TEXTS: Record<string, string> = {
  'unknown-record': "that record isn't in your collection",
  'unknown-track': "that track isn't on this record",
  'unknown-correction': 'nothing to undo',
  'nothing-to-undo': 'nothing to undo',
  'already-undone': 'already undone',
  'not-a-record': 'only while a record is playing',
  'not-ready': 'still starting up — try again',
  timeout: "couldn't reach the kiosk",
  network: "couldn't reach the kiosk",
};

/** Why a correction was refused, from the server's word for it (or
 *  `timeout` / `network` when there was no answer). */
export function refusalText(reason: string): string {
  return TEXTS[reason] ?? "that didn't work";
}

/** The same, as `InlineError` shows it. */
export function inlineErrorCaption(reason: string): string {
  return `! ${refusalText(reason)}`;
}
