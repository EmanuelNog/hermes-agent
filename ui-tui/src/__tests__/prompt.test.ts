import { describe, expect, it } from 'vitest'

import { composerPromptText } from '../lib/prompt.js'

describe('composerPromptText', () => {
  it('returns shell prompt for ! commands', () => {
    expect(composerPromptText('❯', 'coder', true)).toBe('$')
    expect(composerPromptText('❯', 'coder', true, false, 120, 'goal')).toBe('$')
  })

  it('prefixes named profiles onto the normal prompt', () => {
    expect(composerPromptText('❯', 'coder')).toBe('coder ❯')
  })

  it('does not prefix default or custom profiles', () => {
    expect(composerPromptText('❯', 'default')).toBe('❯')
    expect(composerPromptText('❯', 'custom')).toBe('❯')
    expect(composerPromptText('❯')).toBe('❯')
  })

  it('shows the prompt mode between the arrows, blank at slot 0', () => {
    expect(composerPromptText('❯', 'default', false, false, 120, 'none')).toBe('❯')
    expect(composerPromptText('❯', 'default', false, false, 120, 'plan')).toBe('❯ plan ❯')
    expect(composerPromptText('❯', 'coder', false, false, 120, 'goal')).toBe('coder ❯ goal ❯')
    expect(composerPromptText('❯', 'coder', false, false, 120, 'loop')).toBe('coder ❯ loop ❯')
    // Termux keeps its ASCII prompt and appends the mode the same way.
    expect(composerPromptText('❯', 'default', false, true, 80, 'plan')).toBe('> plan >')
  })
})
