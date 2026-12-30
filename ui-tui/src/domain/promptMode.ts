// Composer prompt modes: one Tab-key cycle between a plain prompt and a
// slash-command turn (/plan, /goal, /loop). The mode is a PREFIX applied at
// submit time, never edited into the draft, so the composer always holds exactly
// what the user typed and the prompt line shows the value submit reads.

export const PROMPT_MODES = ['none', 'plan', 'goal', 'loop'] as const

export type PromptMode = (typeof PROMPT_MODES)[number]

export const DEFAULT_PROMPT_MODE: PromptMode = 'none'

export const isPromptMode = (value: unknown): value is PromptMode =>
  typeof value === 'string' && (PROMPT_MODES as readonly string[]).includes(value)

/** Tab order: none → plan → goal → loop → none. */
export const nextPromptMode = (mode: PromptMode): PromptMode =>
  PROMPT_MODES[(PROMPT_MODES.indexOf(mode) + 1) % PROMPT_MODES.length]!

/** What the prompt line prints after the profile arrow; '' at slot 0. */
export const promptModeLabel = (mode: PromptMode): string => (mode === 'none' ? '' : mode)

/** A draft that names its own command (`/…`) or shell line (`!…`) keeps its meaning: no prefix. */
export const promptModeAppliesTo = (text: string): boolean => !/^[/!]/.test(text.trimStart())

/** The submitted text for a draft in `mode`: `/plan …`, `/goal …`, `/loop …`, else unchanged. */
export const withPromptMode = (mode: PromptMode, text: string): string =>
  mode === 'none' || !promptModeAppliesTo(text) ? text : `/${mode} ${text}`
