import { execFile } from 'node:child_process'
import { accessSync, constants } from 'node:fs'
import { delimiter, join } from 'node:path'

import { buildTuiResumeArgv } from './programResume.js'

/**
 * `/fork` inside tmux opens the branch in its OWN window and leaves the current one on the parent,
 * the shape the messaging gateways already give `/branch` (a new thread; `--here` stays put).
 *
 * Everything here is best-effort. A host without tmux, or a tmux server this process cannot reach
 * (a TUI started through `sudo -u` from another user's pane loses `$TMUX` and the socket is
 * another user's), reports why and the caller falls back to resuming in place.
 */

const TMUX_TIMEOUT_MS = 5000
const WINDOW_NAME_MAX = 60

export interface ForkWindowRequest {
  cwd?: null | string
  sessionId: string
  title?: null | string
}

export type ForkWindowResult =
  | { ok: true }
  | { ok: false; reason: 'failed'; error: string }
  | { ok: false; reason: 'no-tmux' }

/** `argv` excludes the binary: the runner execs `tmux` with it. */
export type TmuxRunner = (argv: string[]) => Promise<{ code: null | number; stderr: string }>

/** Pane markers survive a stripped `$TMUX` in TERM, which is what sudo leaves behind. */
export const looksLikeTmuxPane = (env: NodeJS.ProcessEnv = process.env): boolean =>
  Boolean(env.TMUX) || env.TERM_PROGRAM === 'tmux' || (env.TERM ?? '').startsWith('tmux')

/** A tmux window name is a status-bar cell: one short line, no control characters. */
export const windowName = (title: null | string | undefined): null | string => {
  const name = (title ?? '')
    // eslint-disable-next-line no-control-regex -- a window name must not carry terminal controls
    .replace(/[\u0000-\u001f\u007f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()

  return name ? [...name].slice(0, WINDOW_NAME_MAX).join('') : null
}

/**
 * The `hermes` this TUI came from, as an absolute path when this process's PATH can find it. The
 * tmux pane inherits the SERVER's environment (possibly another user's PATH), where a bare
 * `hermes` need not resolve.
 */
function resolveBin(env: NodeJS.ProcessEnv): string {
  const bin = env.HERMES_BIN?.trim() || 'hermes'

  if (bin.includes('/')) {
    return bin
  }

  for (const dir of (env.PATH ?? '').split(delimiter)) {
    if (!dir) {
      continue
    }

    const candidate = join(dir, bin)

    try {
      accessSync(candidate, constants.X_OK)

      return candidate
    } catch {
      // Not in this directory.
    }
  }

  return bin
}

/** The argv that resumes *sessionId* in a fresh TUI: the launcher's own recorded command when
 *  OSC 7577 supplied one (profile, flags, bin path), else `hermes --tui --resume`. */
export function resumeArgv(sessionId: string, env: NodeJS.ProcessEnv = process.env): string[] {
  const recorded = buildTuiResumeArgv(sessionId)

  return recorded?.length ? [...recorded] : [resolveBin(env), '--tui', '--resume', sessionId]
}

/**
 * One `tmux new-window` argv that runs *argv* in a new pane at the fork's cwd. The pairs are applied
 * with `env(1)`: the pane inherits the tmux server's environment, which predates this TUI (no
 * `HERMES_HOME` for a `-p` launch, possibly another `PATH`).
 */
export function buildForkWindowArgv(
  req: ForkWindowRequest,
  argv: readonly string[],
  env: NodeJS.ProcessEnv = process.env
): string[] {
  const out = ['new-window']
  const cwd = req.cwd?.trim()

  if (cwd) {
    out.push('-c', cwd)
  }

  const name = windowName(req.title)

  if (name) {
    out.push('-n', name)
  }

  out.push('--')

  const pairs: string[] = []

  for (const key of ['HERMES_HOME', 'PATH'] as const) {
    const value = env[key]?.trim()

    if (value) {
      pairs.push(`${key}=${value}`)
    }
  }

  if (pairs.length) {
    out.push('env', ...pairs)
  }

  out.push(...argv)

  return out
}

const runTmux: TmuxRunner = argv =>
  new Promise(resolve => {
    execFile('tmux', argv, { timeout: TMUX_TIMEOUT_MS }, (error, _stdout, stderr) => {
      if (!error) {
        resolve({ code: 0, stderr: '' })

        return
      }

      resolve({
        code: typeof error.code === 'number' ? error.code : null,
        stderr: (stderr || error.message || '').trim()
      })
    })
  })

/** Open the fork's session in a new tmux window. Never throws: the caller falls back in place. */
export async function openForkWindow(
  req: ForkWindowRequest,
  deps: { env?: NodeJS.ProcessEnv; run?: TmuxRunner } = {}
): Promise<ForkWindowResult> {
  const env = deps.env ?? process.env

  if (!env.TMUX) {
    return { ok: false, reason: 'no-tmux' }
  }

  const result = await (deps.run ?? runTmux)(buildForkWindowArgv(req, resumeArgv(req.sessionId, env), env))

  if (result.code === 0) {
    return { ok: true }
  }

  return {
    error: result.stderr || `tmux exited ${result.code === null ? 'without a status' : result.code}`,
    ok: false,
    reason: 'failed'
  }
}
