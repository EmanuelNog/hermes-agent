import { beforeEach, describe, expect, it, vi } from 'vitest'

import { createGatewayEventHandler } from '../app/createGatewayEventHandler.js'
import { createServerRequestHandler } from '../app/createServerRequestHandler.js'
import { resetOverlayState } from '../app/overlayStore.js'
import { resetServerRequestsForTests } from '../app/serverRequestStore.js'
import { turnController } from '../app/turnController.js'
import { resetTurnState } from '../app/turnStore.js'
import { patchUiState, resetUiState } from '../app/uiStore.js'
import { shouldRingBell } from '../lib/bell.js'

const ref = <T>(current: T) => ({ current })

const makeCtx = (flags: { bellOnAttention?: boolean; bellOnComplete: boolean; bellOnPrompt?: boolean }) => {
  const write = vi.fn()
  const stdout = { isTTY: true, write }
  const ctx = {
    composer: {
      dequeue: () => undefined,
      queueEditRef: ref<null | number>(null),
      sendQueued: vi.fn(),
      setInput: vi.fn()
    },
    gateway: {
      gw: { request: vi.fn(async () => null) },
      rpc: vi.fn(async () => null)
    },
    session: {
      STARTUP_RESUME_ID: '',
      colsRef: ref(80),
      newSession: vi.fn(),
      resetSession: vi.fn(),
      resumeById: vi.fn(),
      setCatalog: vi.fn()
    },
    submission: { submitRef: { current: vi.fn() } },
    system: { ...flags, stdout, sys: vi.fn() },
    transcript: { appendMessage: vi.fn(), panel: vi.fn(), setHistoryItems: vi.fn() },
    voice: { setProcessing: vi.fn(), setRecording: vi.fn(), setVoiceEnabled: vi.fn(), setVoiceTts: vi.fn() }
  } as any

  return { ctx, write }
}

describe('shouldRingBell', () => {
  it('attention mode rings only for clarify, error and interrupted', () => {
    const cfg = { bellOnAttention: true, bellOnComplete: true, bellOnPrompt: true }

    expect(shouldRingBell(cfg, 'clarify')).toBe(true)
    expect(shouldRingBell(cfg, 'error')).toBe(true)
    expect(shouldRingBell(cfg, 'interrupted')).toBe(true)
    expect(shouldRingBell(cfg, 'complete')).toBe(false)
    expect(shouldRingBell(cfg, 'prompt')).toBe(false)
  })

  it('legacy flags keep their old meanings when attention mode is off', () => {
    expect(shouldRingBell({ bellOnComplete: false, bellOnPrompt: false }, 'clarify')).toBe(false)
    expect(shouldRingBell({ bellOnComplete: false, bellOnPrompt: true }, 'clarify')).toBe(true)
    expect(shouldRingBell({ bellOnComplete: false, bellOnPrompt: true }, 'prompt')).toBe(true)
    expect(shouldRingBell({ bellOnComplete: true, bellOnPrompt: false }, 'complete')).toBe(true)
    expect(shouldRingBell({ bellOnComplete: true, bellOnPrompt: false }, 'clarify')).toBe(false)
  })
})

describe('attention-only bell in the TUI', () => {
  beforeEach(() => {
    resetOverlayState()
    resetUiState()
    resetTurnState()
    resetServerRequestsForTests()
    turnController.fullReset()
    patchUiState({ sid: 'focused' })
  })

  const setup = (flags = { bellOnAttention: true, bellOnComplete: true, bellOnPrompt: true }) => {
    const { ctx, write } = makeCtx(flags)
    const onEvent = createGatewayEventHandler(ctx)
    const emit = (type: string, payload: Record<string, unknown> = {}) =>
      onEvent({ payload, session_id: 'focused', type } as any)

    return { emit, write }
  }

  it('stays silent on a normal completion and rings on error and interrupted turns', () => {
    const { emit, write } = setup()

    emit('message.complete', { status: 'complete', text: 'done' })
    expect(write).not.toHaveBeenCalled()

    emit('message.complete', { error: 'boom', status: 'error', text: 'Error: boom' })
    expect(write).toHaveBeenCalledTimes(1)
    write.mockClear()

    emit('message.complete', { status: 'interrupted', text: 'half' })
    expect(write).toHaveBeenCalledTimes(1)
  })

  it('rings when the local interrupt flag sealed the turn', () => {
    const { emit, write } = setup()

    turnController.interrupted = true
    emit('message.complete', { status: 'interrupted', text: 'half' })
    expect(write).toHaveBeenCalledTimes(1)
  })

  it('rings on a turn error event', () => {
    const { emit, write } = setup()

    emit('error', { message: 'turn failed' })
    expect(write).toHaveBeenCalledTimes(1)
  })

  it('rings for a clarify prompt but not for an approval prompt', () => {
    const { emit, write } = setup()

    emit('clarify.request', {
      execution_generation: 1,
      prompt_id: 'p-clarify',
      questions: [{ qid: 'q0', question: 'Which colour?' }]
    })
    expect(write).toHaveBeenCalledTimes(1)
    write.mockClear()

    emit('approval.request', {
      command: 'rm -rf build',
      execution_generation: 1,
      prompt_id: 'p-approval'
    })
    expect(write).not.toHaveBeenCalled()
  })

  it('tells the prompt handler which prompt kind is opening', () => {
    const ringPromptBell = vi.fn()
    const handle = createServerRequestHandler({ ringPromptBell, setStatus: vi.fn() })
    const request = (method: string, params: Record<string, unknown>) => ({
      fail: vi.fn(),
      id: `srq-${method}`,
      method,
      params,
      respond: vi.fn()
    })

    handle(request('clarify', { questions: [{ qid: 'q0', question: 'Which?' }], session_id: 'focused' }) as any)
    handle(request('approval', { command: 'ls', session_id: 'focused' }) as any)

    expect(ringPromptBell.mock.calls.map(call => call[0])).toEqual(['clarify', 'prompt'])
  })
})
