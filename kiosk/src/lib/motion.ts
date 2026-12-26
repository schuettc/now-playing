/**
 * Motion timings — sourced from
 * docs/features/confirmed-fingerprint-coverage/design-output/README.md
 * § "Motion". Centralized so all surfaces feel consistent.
 *
 * Durations in seconds (Framer Motion convention) unless noted.
 */
export const MOTION = {
  /** Pointerdown press (transform). 80ms. */
  buttonPress: 0.08,
  /** Background/color hover. 140ms. */
  hover: 0.14,
  /** Tracklist row chevron translate / padding shift. 160ms. */
  rowShift: 0.16,
  /** Album card hover lift. 180ms. */
  cardLift: 0.18,
  /** LearningChip entrance. 320ms ease-out. */
  chipIn: 0.32,
  /** Post-tap green flash duration on tracklist row, ms. */
  confirmFlashMs: 1400,
  /** GuessConfirm auto-dismiss when the guess carries no `expires_in_s`, ms. */
  guessTimeoutMs: 60_000,
  /** LearningChip auto-dismiss, ms. */
  learningChipMs: 3_500,
  /** identifying → needs-id timeout. Covers ~3 heartbeats (3 × 15s),
      enough for blind fingerprint discovery to converge. Ms. */
  identifyingTimeoutMs: 45_000,
  /** How long a correction waits for the server, ms. */
  correctTimeoutMs: 5_000,
  /** How long a tapped row stays lit when the feed never answers, ms. */
  tapUnansweredMs: 8_000,
  /** How long "Undone" shows, ms. */
  undoneMs: 10_000,
  /** InlineError auto-dismiss, ms. */
  inlineErrorMs: 6_000,
} as const;
