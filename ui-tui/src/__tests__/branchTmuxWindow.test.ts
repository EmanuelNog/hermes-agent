import { beforeEach, expect, it, vi } from 'vitest'

import { createSlashHandler } from '../app/createSlashHandler.js'
import { getUiState, patchUiState, resetUiState } from '../app/uiStore.js'

const tmux = vi.hoisted(() => ({
  looksLikeTmuxPane: vi.fn(() => false),
  openForkWindow: vi.fn(async (_req: unknown): Promise<unknown> => ({ ok: false, reason: 'no-tmux' }))
}))

vi.mock('../lib/tmuxWindow.js', () => ({
  buildForkWindowArgv: vi.fn(),
  looksLikeTmuxPane: tmux.looksLikeTmuxPane,
  openForkWindow: tmux.openForkWindow,
  resumeArgv: vi.fn(),
  windowName: vi.fn()
}))

const info = { model: 'm', skills: {}, tools: {}, execution_epoch: '1', execution_generation: 4 }

function harness({ canonical = true }: { canonical?: boolean } = {}) {
  const request = vi.fn(async (method: string, params?: Record<string, unknown>) => {
    if (method === 'session.resume') {
      return { session_id: 'owner', revision: 8, execution_generation: 4, info, messages: [] }
    }

    if (method === 'session.info') {
      return { title: params?.session_id === 'child' ? 'Parent #2' : 'Parent' }
    }

    if (method === 'session.mutate') {
      return { branched_session_id: 'child', execution_generation: 5 }
    }

    if (method === 'session.branch') {
      return { session_id: 'child', title: 'Parent #2' }
    }

    return {}
  })
  const sys = vi.fn()

  const ctx = {
    slashFlightRef: { current: 0 },
    gateway: { gw: { isCanonical: canonical, request }, rpc: request },
    transcript: { sys, setHistoryItems: vi.fn() },
    local: { maybeWarn: vi.fn() },
    session: {
      resumeById: vi.fn(async () => {
        // The real resume RPC lands the child: the view (and uiState.sid) follows it.
        patchUiState({ sid: 'child' })
      })
    },
    composer: { enqueue: vi.fn() }
  }

  return { ctx, request, slash: createSlashHandler(ctx as any), sys }
}

beforeEach(() => {
  resetUiState()
  patchUiState({ info, sid: 'owner' })
  tmux.looksLikeTmuxPane.mockReset()
  tmux.looksLikeTmuxPane.mockReturnValue(false)
  tmux.openForkWindow.mockReset()
  tmux.openForkWindow.mockResolvedValue({ ok: false, reason: 'no-tmux' })
})

it('opens the fork in a new tmux window and keeps this window on the parent', async () => {
  tmux.openForkWindow.mockResolvedValue({ ok: true })
  const { ctx, slash, sys } = harness()

  slash('/fork Child name')

  await vi.waitFor(() => expect(sys).toHaveBeenCalled())
  expect(tmux.openForkWindow).toHaveBeenCalledWith({ cwd: undefined, sessionId: 'child', title: 'Parent #2' })
  expect(ctx.session.resumeById).not.toHaveBeenCalled()
  expect(sys).toHaveBeenCalledWith('branched → Parent #2 · opened in a new tmux window')
  expect(getUiState().sid).toBe('owner')
})

it('falls back to this window and says why when the tmux server is out of reach', async () => {
  // A TUI started through `sudo -u` from another user's pane keeps TERM=tmux but loses $TMUX.
  tmux.looksLikeTmuxPane.mockReturnValue(true)
  const { ctx, slash, sys } = harness()

  slash('/fork')

  await vi.waitFor(() => expect(ctx.session.resumeById).toHaveBeenCalledWith('child'))
  expect(sys).toHaveBeenCalledWith('branched → Parent #2')
  expect(sys).toHaveBeenCalledWith(
    'no tmux window ($TMUX is unset — this TUI cannot reach the tmux server) — the branch opened in this window'
  )
})

it('/fork --here branches into this window even when tmux can host it', async () => {
  tmux.openForkWindow.mockResolvedValue({ ok: true })
  const { ctx, request, slash } = harness()

  slash('/fork --here Child name')

  await vi.waitFor(() => expect(ctx.session.resumeById).toHaveBeenCalledWith('child'))
  expect(tmux.openForkWindow).not.toHaveBeenCalled()
  expect(request).toHaveBeenCalledWith('session.mutate', expect.objectContaining({ payload: { title: 'Child name' } }))
})

it('lands the legacy session.branch in a tmux window too', async () => {
  tmux.openForkWindow.mockResolvedValue({ ok: true })
  const { ctx, request, slash, sys } = harness({ canonical: false })

  slash('/fork Child')

  await vi.waitFor(() => expect(sys).toHaveBeenCalled())
  expect(request).toHaveBeenCalledWith('session.branch', { name: 'Child', session_id: 'owner' })
  expect(ctx.session.resumeById).not.toHaveBeenCalled()
  expect(sys).toHaveBeenCalledWith('branched → Parent #2 · opened in a new tmux window')
})

it('a plain-terminal fork keeps the historical in-place switch with no tmux note', async () => {
  const { ctx, slash, sys } = harness()

  slash('/branch')

  await vi.waitFor(() => expect(ctx.session.resumeById).toHaveBeenCalledWith('child'))
  expect(sys).toHaveBeenCalledWith('branched → Parent #2')
  expect(sys).not.toHaveBeenCalledWith(expect.stringContaining('no tmux window'))
})
