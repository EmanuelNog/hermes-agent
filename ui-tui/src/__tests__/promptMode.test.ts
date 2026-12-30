import { describe, expect, it } from 'vitest'

import {
  DEFAULT_PROMPT_MODE,
  isPromptMode,
  nextPromptMode,
  PROMPT_MODES,
  promptModeAppliesTo,
  promptModeLabel,
  withPromptMode
} from '../domain/promptMode.js'

describe('promptMode', () => {
  it('cycles none → plan → goal → loop → none', () => {
    expect(PROMPT_MODES).toEqual(['none', 'plan', 'goal', 'loop'])
    expect(DEFAULT_PROMPT_MODE).toBe('none')
    expect(nextPromptMode('none')).toBe('plan')
    expect(nextPromptMode('plan')).toBe('goal')
    expect(nextPromptMode('goal')).toBe('loop')
    expect(nextPromptMode('loop')).toBe('none')
  })

  it('labels slot 0 as blank and every other slot by its command name', () => {
    expect(promptModeLabel('none')).toBe('')
    expect(promptModeLabel('plan')).toBe('plan')
    expect(promptModeLabel('goal')).toBe('goal')
    expect(promptModeLabel('loop')).toBe('loop')
  })

  it('validates unknown values', () => {
    expect(isPromptMode('plan')).toBe(true)
    expect(isPromptMode('build')).toBe(false)
    expect(isPromptMode(null)).toBe(false)
  })

  it('prefixes a plain draft with the slot’s slash command at submit', () => {
    expect(withPromptMode('none', 'ship it')).toBe('ship it')
    expect(withPromptMode('plan', 'ship it')).toBe('/plan ship it')
    expect(withPromptMode('goal', 'ship it')).toBe('/goal ship it')
    expect(withPromptMode('loop', 'ship it')).toBe('/loop ship it')
    // Multi-line drafts keep their interior verbatim.
    expect(withPromptMode('goal', 'line one\nline two')).toBe('/goal line one\nline two')
  })

  it('never rewrites a draft that already names its own command or shell line', () => {
    expect(promptModeAppliesTo('/model gpt')).toBe(false)
    expect(promptModeAppliesTo('  /compact')).toBe(false)
    expect(promptModeAppliesTo('!git status')).toBe(false)
    expect(promptModeAppliesTo('plain words')).toBe(true)
    expect(withPromptMode('goal', '/model gpt')).toBe('/model gpt')
    expect(withPromptMode('plan', '!git status')).toBe('!git status')
  })
})
