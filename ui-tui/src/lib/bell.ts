// Terminal-bell policy shared by the Ink TUI's event and server-request paths.
//
// `bell_on_attention` is an attention-only mode that overrides the legacy
// `bell_on_complete` / `bell_on_prompt` booleans: ring only when Hermes asks a
// clarify question, or a turn finishes in error / is interrupted. A normal
// completion or any other blocking prompt stays silent.

export type BellSignal = 'clarify' | 'complete' | 'error' | 'interrupted' | 'prompt'

export interface BellConfig {
  bellOnAttention?: boolean
  bellOnComplete?: boolean
  bellOnPrompt?: boolean
}

export const shouldRingBell = (cfg: BellConfig, signal: BellSignal): boolean => {
  if (cfg.bellOnAttention) {
    return signal === 'clarify' || signal === 'error' || signal === 'interrupted'
  }

  if (signal === 'clarify' || signal === 'prompt') {
    return Boolean(cfg.bellOnPrompt)
  }

  return Boolean(cfg.bellOnComplete)
}
