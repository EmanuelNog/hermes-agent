import { PassThrough } from 'node:stream'

import { renderSync, Text } from '@hermes/ink'
import React from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { patchUiState, resetUiState } from '../app/uiStore.js'
import { useSubmission } from '../app/useSubmission.js'

let cleanup = () => {}

afterEach(() => {
  cleanup()
  cleanup = () => {}
  resetUiState()
})

/**
 * An idle session's composer submission. `slash` stands in for the slash handler
 * (`createSlashHandler`): a routed prompt mode must arrive there as a slash
 * command, a plain prompt as `prompt.submit`, and a shell line as `shell.exec`.
 */
function mount(composerInput: string) {
  resetUiState()
  patchUiState({
    busy: false,
    gatewayConnected: true,
    info: { profile_name: 'default', stored_session_id: 'stored-owner' } as any,
    sid: 'owner',
    status: 'ready'
  })

  const slash = vi.fn((_command: string, _submission?: unknown) => true)
  const history: string[] = []
  const request = vi.fn(async () => null)
  const clearIn = vi.fn()
  const noop = () => {}
  let submission!: ReturnType<typeof useSubmission>

  function Harness() {
    submission = useSubmission({
      appendMessage: noop,
      composerActions: {
        clearIn,
        collapsePaste: (value?: string) => value ?? '',
        pushHistory: (text: string) => history.push(text)
      } as any,
      composerRefs: { queueRef: { current: [] }, queueEditRef: { current: null }, tokensRef: { current: [] } } as any,
      composerState: { completions: [], input: composerInput, inputBuf: [], queuedDisplay: [] } as any,
      gw: { isCanonical: true, request } as any,
      setLastUserMsg: noop,
      slashRef: { current: slash },
      submitRef: { current: noop },
      sys: noop
    })

    return <Text>x</Text>
  }

  const instance = renderSync(<Harness />, {
    patchConsole: false,
    stdin: new PassThrough() as any,
    stdout: Object.assign(new PassThrough(), { columns: 80, isTTY: false, rows: 20 }) as any,
    stderr: new PassThrough() as any
  })

  cleanup = () => instance.unmount()

  return { clearIn, history, request, slash, submit: () => submission.submit(composerInput) }
}

it.each([
  ['plan', '/plan ship it'],
  ['goal', '/goal ship it'],
  ['loop', '/loop ship it']
])('mode %s routes a plain draft to the slash handler prefixed with its command', (mode, expected) => {
  const h = mount('ship it')

  patchUiState({ promptMode: mode as any })
  void h.submit()

  expect(h.slash).toHaveBeenCalledTimes(1)
  expect(h.slash.mock.calls[0]![0]).toBe(expected)
  // The transcript echo and history carry what was sent, the draft is cleared.
  expect(h.history).toEqual([expected])
  expect(h.clearIn).toHaveBeenCalled()
})

it('mode none submits the plain prompt with no prefix', () => {
  const h = mount('ship it')

  void h.submit()

  expect(h.slash).not.toHaveBeenCalled()
  expect(h.request).toHaveBeenCalledWith('prompt.submit', expect.objectContaining({ text: 'ship it' }))
})

it('a typed slash command or shell line keeps its own meaning in any mode', () => {
  const slashDraft = mount('/model gpt')

  patchUiState({ promptMode: 'goal' })
  void slashDraft.submit()
  expect(slashDraft.slash.mock.calls[0]![0]).toBe('/model gpt')

  resetUiState()
  const shellDraft = mount('!ls')

  patchUiState({ promptMode: 'goal' })
  void shellDraft.submit()
  expect(shellDraft.slash).not.toHaveBeenCalled()
  expect(shellDraft.request).toHaveBeenCalledWith('shell.exec', expect.objectContaining({ command: 'ls' }))
})
