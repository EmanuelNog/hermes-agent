import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { consumeProgramResumeEnv, resetProgramResumeStateForTests } from '../lib/programResume.js'
import { buildForkWindowArgv, looksLikeTmuxPane, openForkWindow, resumeArgv, windowName } from '../lib/tmuxWindow.js'

const ENV = {
  HERMES_HOME: '/home/u/.hermes',
  PATH: '/opt/hermes/bin:/usr/bin',
  TMUX: '/tmp/tmux-1001/default,42,0'
} as NodeJS.ProcessEnv

afterEach(() => {
  resetProgramResumeStateForTests()
})

describe('resumeArgv', () => {
  it('uses the launch command the OSC 7577 prefix recorded (profile, bin path, flags)', () => {
    consumeProgramResumeEnv({
      HERMES_TUI_RESUME_ARGV: JSON.stringify(['/opt/hermes/bin/hermes', '-p', 'work', '--tui']),
      OSC7577_TOKEN: 'a'.repeat(22)
    })

    expect(resumeArgv('child', { PATH: '/usr/bin' })).toEqual([
      '/opt/hermes/bin/hermes',
      '-p',
      'work',
      '--tui',
      '--resume',
      'child'
    ])
  })

  it('falls back to hermes --tui and resolves the launcher through this PATH', () => {
    const dir = mkdtempSync(join(tmpdir(), 'hermes-tmux-'))
    const bin = join(dir, 'hermes')
    writeFileSync(bin, '#!/bin/sh\nexit 0\n')
    chmodSync(bin, 0o755)

    try {
      expect(resumeArgv('child', { PATH: `${dir}:/usr/bin` })).toEqual([bin, '--tui', '--resume', 'child'])
    } finally {
      rmSync(dir, { force: true, recursive: true })
    }

    expect(resumeArgv('child', { HERMES_BIN: '/abs/hermes', PATH: '' })).toEqual([
      '/abs/hermes',
      '--tui',
      '--resume',
      'child'
    ])
    expect(resumeArgv('child', { PATH: '/nowhere' })).toEqual(['hermes', '--tui', '--resume', 'child'])
  })
})

describe('buildForkWindowArgv', () => {
  it('makes one new window at the session cwd, named for the branch, carrying the env the pane lacks', () => {
    expect(
      buildForkWindowArgv(
        { cwd: '/repo/app', sessionId: 'child', title: 'Parent #2' },
        ['hermes', '--tui', '--resume', 'child'],
        ENV
      )
    ).toEqual([
      'new-window',
      '-c',
      '/repo/app',
      '-n',
      'Parent #2',
      '--',
      'env',
      'HERMES_HOME=/home/u/.hermes',
      'PATH=/opt/hermes/bin:/usr/bin',
      'hermes',
      '--tui',
      '--resume',
      'child'
    ])
  })

  it('omits what it does not have: no cwd, no name, no env pairs', () => {
    expect(buildForkWindowArgv({ sessionId: 's' }, ['hermes', '--tui', '--resume', 's'], {})).toEqual([
      'new-window',
      '--',
      'hermes',
      '--tui',
      '--resume',
      's'
    ])
  })

  it('keeps the window name a single short status-bar cell', () => {
    expect(windowName('one\ntwo\t three')).toBe('one two three')
    expect(windowName('   ')).toBeNull()
    expect(windowName(undefined)).toBeNull()
    expect(windowName('x'.repeat(200))).toHaveLength(60)
  })
})

describe('looksLikeTmuxPane', () => {
  it('knows the pane markers even when $TMUX was stripped', () => {
    expect(looksLikeTmuxPane({ TMUX: '/tmp/tmux-1000/default,1,0' })).toBe(true)
    expect(looksLikeTmuxPane({ TERM: 'tmux-256color' })).toBe(true)
    expect(looksLikeTmuxPane({ TERM_PROGRAM: 'tmux' })).toBe(true)
    expect(looksLikeTmuxPane({ TERM: 'xterm-256color' })).toBe(false)
  })
})

describe('openForkWindow', () => {
  it('does not run tmux when this process is not inside a pane', async () => {
    const run = vi.fn()

    await expect(openForkWindow({ sessionId: 's' }, { env: { PATH: '/usr/bin' }, run })).resolves.toEqual({
      ok: false,
      reason: 'no-tmux'
    })
    expect(run).not.toHaveBeenCalled()
  })

  it('opens the window through tmux', async () => {
    const run = vi.fn(async (_argv: string[]): Promise<{ code: null | number; stderr: string }> => ({
      code: 0,
      stderr: ''
    }))

    await expect(openForkWindow({ cwd: '/w', sessionId: 's', title: 't' }, { env: ENV, run })).resolves.toEqual({
      ok: true
    })
    expect(run).toHaveBeenCalledTimes(1)
    expect(run.mock.calls[0]![0][0]).toBe('new-window')
    expect(run.mock.calls[0]![0]).toEqual(expect.arrayContaining(['--resume', 's']))
  })

  it('reports tmux stderr when the server refuses the window', async () => {
    const run = vi.fn(async (_argv: string[]): Promise<{ code: null | number; stderr: string }> => ({
      code: 1,
      stderr: 'no such session: main'
    }))

    await expect(openForkWindow({ sessionId: 's' }, { env: ENV, run })).resolves.toEqual({
      ok: false,
      reason: 'failed',
      error: 'no such session: main'
    })
  })
})

describe('openForkWindow — pane of another account (sudo -u)', () => {
  const PANE_ENV = { PATH: '/usr/bin', SUDO_USER: 'nog', TERM: 'tmux-256color' } as NodeJS.ProcessEnv

  it('asks the installed helper, naming the pane tty and the desktop user sudo recorded', async () => {
    const runSudo = vi.fn(async (_argv: string[]): Promise<{ code: null | number; stderr: string }> => ({
      code: 0,
      stderr: ''
    }))

    await expect(
      openForkWindow(
        { cwd: '/repo/app', sessionId: 'child', title: 'Parent #2' },
        { env: PANE_ENV, helperExists: true, runSudo, tty: '/dev/pts/12' }
      )
    ).resolves.toEqual({ ok: true })
    expect(runSudo).toHaveBeenCalledWith([
      '-n',
      '-u',
      'nog',
      '/usr/local/sbin/hermes-tmux-fork',
      'child',
      '/repo/app',
      '/dev/pts/12',
      'Parent #2'
    ])
  })

  it('stays no-tmux when the helper is not installed', async () => {
    const runSudo = vi.fn()

    await expect(
      openForkWindow({ sessionId: 's' }, { env: PANE_ENV, helperExists: false, runSudo, tty: '/dev/pts/12' })
    ).resolves.toEqual({ ok: false, reason: 'no-tmux' })
    expect(runSudo).not.toHaveBeenCalled()
  })

  it('stays no-tmux when the client has no tty to identify its pane by', async () => {
    const runSudo = vi.fn()

    await expect(
      openForkWindow({ sessionId: 's' }, { env: PANE_ENV, helperExists: true, runSudo, tty: null })
    ).resolves.toEqual({ ok: false, reason: 'no-tmux' })
    expect(runSudo).not.toHaveBeenCalled()
  })

  it('never calls sudo from a plain terminal', async () => {
    const runSudo = vi.fn()

    await expect(
      openForkWindow(
        { sessionId: 's' },
        { env: { PATH: '/usr/bin', TERM: 'xterm-256color' }, helperExists: true, runSudo, tty: '/dev/pts/3' }
      )
    ).resolves.toEqual({ ok: false, reason: 'no-tmux' })
    expect(runSudo).not.toHaveBeenCalled()
  })

  it('surfaces sudo/helper stderr (no NOPASSWD rule, tty not a pane of that server)', async () => {
    const runSudo = vi.fn(async (_argv: string[]): Promise<{ code: null | number; stderr: string }> => ({
      code: 1,
      stderr: 'sudo: a password is required'
    }))

    await expect(
      openForkWindow({ sessionId: 's' }, { env: PANE_ENV, helperExists: true, runSudo, tty: '/dev/pts/12' })
    ).resolves.toEqual({ ok: false, reason: 'failed', error: 'sudo: a password is required' })
  })
})
