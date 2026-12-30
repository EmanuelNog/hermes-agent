import { EventEmitter } from 'node:events'
import { PassThrough } from 'node:stream'

import { renderSync } from '@hermes/ink'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { resetOverlayState } from '../app/overlayStore.js'
import { getUiState, patchUiState, resetUiState } from '../app/uiStore.js'
import { useInputHandlers } from '../app/useInputHandlers.js'

class FakeInput extends EventEmitter {
  chunks: string[] = []
  isRaw = false
  isTTY = true
  readableLength = 0
  ref = vi.fn()
  unref = vi.fn()
  setEncoding = vi.fn()
  setRawMode = vi.fn()

  read() {
    const next = this.chunks.shift() ?? null
    this.readableLength = this.chunks.length

    return next
  }

  send(data: string) {
    this.chunks.push(data)
    this.readableLength = this.chunks.length
    this.emit('readable')
  }
}

let unmount = () => {}

beforeEach(() => {
  resetUiState()
  resetOverlayState()
  patchUiState({ busy: false, sid: 'owner' })
})

afterEach(() => {
  unmount()
  unmount = () => {}
  resetUiState()
  resetOverlayState()
})

function mount(overrides: { completions?: { display: string; text: string }[]; input?: string } = {}) {
  const setInput = vi.fn()
  const rpc = vi.fn(async () => null)
  const stdin = new FakeInput()
  const stdout = Object.assign(new PassThrough(), { columns: 80, isTTY: false, rows: 24 })

  function Harness() {
    useInputHandlers({
      actions: { countPrompts: () => 2, dispatchSubmission: vi.fn(), openBacktrack: vi.fn(), sys: vi.fn() },
      composer: {
        actions: { clearIn: vi.fn(), setInput },
        refs: { queueRef: { current: [] } },
        state: {
          compIdx: 0,
          compReplace: 1,
          completions: overrides.completions ?? [],
          historyIdx: null,
          input: overrides.input ?? '',
          inputBuf: [],
          queueEditIdx: null,
          tokens: []
        }
      },
      gateway: { gw: { isCanonical: true }, rpc },
      terminal: { hasSelection: false, stdout },
      voice: { recordKey: 'ctrl+b' },
      wheelStep: 3
    } as any)

    return null
  }

  const instance = renderSync(<Harness />, {
    exitOnCtrlC: false,
    patchConsole: false,
    stdin: stdin as any,
    stdout: stdout as any
  })

  unmount = () => instance.unmount()

  return { rpc, setInput, stdin }
}

const mode = () => getUiState().promptMode

it('Tab cycles the prompt mode through the slots and wraps back to none', async () => {
  const { setInput, stdin } = mount({ input: 'ship it' })

  expect(mode()).toBe('none')
  stdin.send('\t')
  await vi.waitFor(() => expect(mode()).toBe('plan'))
  stdin.send('\t')
  await vi.waitFor(() => expect(mode()).toBe('goal'))
  stdin.send('\t')
  await vi.waitFor(() => expect(mode()).toBe('loop'))
  stdin.send('\t')
  await vi.waitFor(() => expect(mode()).toBe('none'))
  // Cycling never rewrites the draft — the mode is a submit-time prefix.
  expect(setInput).not.toHaveBeenCalled()
})

it('Tab applies the highlighted completion while the completion menu is open and leaves the mode alone', async () => {
  const { setInput, stdin } = mount({ completions: [{ display: 'plan', text: 'plan' }], input: '/pl' })

  stdin.send('\t')
  await vi.waitFor(() => expect(setInput).toHaveBeenCalledWith('/plan'))
  expect(mode()).toBe('none')
})

it('Shift+Tab stays the yolo toggle and does not cycle the mode', async () => {
  const { rpc, stdin } = mount()

  stdin.send('\x1b[Z')
  await vi.waitFor(() => expect(rpc).toHaveBeenCalledWith('config.set', { key: 'yolo', session_id: 'owner' }))
  expect(mode()).toBe('none')
})
