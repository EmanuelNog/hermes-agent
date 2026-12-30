import { type PromptMode, promptModeLabel } from '../domain/promptMode.js'

const TERMUX_SAFE_PROMPT: string = '>'

export function composerPromptText(
  prompt: string,
  profileName?: null | string,
  shellMode = false,
  termuxMode = false,
  totalCols?: number,
  mode: PromptMode = 'none'
): string {
  if (shellMode) {
    return '$'
  }

  // Mode sits between the prompt arrow and the input: `coder ❯ plan ❯ `,
  // `❯ goal ❯ ` on the default profile, unchanged at slot 0.
  const withMode = (base: string, arrow = prompt) => {
    const label = promptModeLabel(mode)

    return label ? `${base} ${label} ${arrow}` : base
  }

  if (termuxMode) {
    // Termux fonts/terminal backends can render decorative prompt glyphs with
    // ambiguous width; keep the live composer marker strictly single-cell ASCII
    // so we never leave stale arrow artifacts while typing.
    const basePrompt = TERMUX_SAFE_PROMPT

    // On very wide panes we can still include profile context. On narrow/mobile
    // panes this burns precious columns and increases wrap/clipping risk.
    const wideEnoughForProfile = (totalCols ?? 0) >= 90

    if (wideEnoughForProfile && profileName && !['default', 'custom'].includes(profileName)) {
      return withMode(`${profileName} ${basePrompt}`, basePrompt)
    }

    return withMode(basePrompt, basePrompt)
  }

  if (profileName && !['default', 'custom'].includes(profileName)) {
    return withMode(`${profileName} ${prompt}`)
  }

  return withMode(prompt)
}
