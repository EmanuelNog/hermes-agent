import { Box, Text } from '@hermes/ink'
import { memo } from 'react'

// A cell is [tr,tg,tb,ta, br,bg,bb,ba] — the top + bottom pixel of one
// half-block, as produced by the `pet.cells` and `image.render` gateway RPCs.
export type HalfBlockCell = number[]
export type CellGrid = HalfBlockCell[][]

// A quadrant cell is [codepoint, r,g,b, br,bg,bb] — one block element plus the colour of the
// filled sub-cells (fg) and of the background (bg), -1 where that layer is not painted. Four
// 2x2 sub-pixels per cell: double the horizontal detail of a half-block at the same budget.
export type QuadrantCell = number[]
export type QuadrantGrid = QuadrantCell[][]

const UPPER_HALF = '▀'
const LOWER_HALF = '▄'

const hex = (r: number, g: number, b: number) =>
  `#${[r, g, b]
    .map(v =>
      Math.max(0, Math.min(255, v | 0))
        .toString(16)
        .padStart(2, '0')
    )
    .join('')}`

/**
 * Renders a cell grid (a petdex frame, an inline image) as truecolor
 * half-blocks using native Ink color props (no raw ANSI, so width measurement
 * stays correct). The engine (`agent/terminal_image.py`) does the decode +
 * downscale; this is a thin painter.
 */
export const HalfBlockImage = memo(function HalfBlockImage({ grid }: { grid: CellGrid }) {
  if (!grid.length) {
    return null
  }

  return (
    <Box flexDirection="column">
      {grid.map((row, y) => (
        <Box key={y}>
          {row.map((cell, x) => {
            const [tr, tg, tb, ta, br, bg, bb, ba] = cell
            const top = (ta ?? 0) >= 32
            const bot = (ba ?? 0) >= 32

            if (!top && !bot) {
              return <Text key={x}> </Text>
            }

            // Both halves opaque → fg=top over bg=bottom. One half opaque →
            // draw it fg-only so the other stays the terminal bg (no black
            // boxes bleeding around transparent sprite edges).
            if (top && bot) {
              return (
                <Text backgroundColor={hex(br, bg, bb)} color={hex(tr, tg, tb)} key={x}>
                  {UPPER_HALF}
                </Text>
              )
            }

            return top ? (
              <Text color={hex(tr, tg, tb)} key={x}>
                {UPPER_HALF}
              </Text>
            ) : (
              <Text color={hex(br, bg, bb)} key={x}>
                {LOWER_HALF}
              </Text>
            )
          })}
        </Box>
      ))}
    </Box>
  )
})

/**
 * Renders a quadrant grid: one block element per cell, its shape the quadrant mask of the
 * sub-pixels that round to the foreground colour. Same painter rules as half-blocks (fg over
 * bg, -1 leaves the terminal background alone), but the engine — not this component — decided
 * the glyph, so nothing here can disagree with what the encoder measured.
 */
export const QuadrantImage = memo(function QuadrantImage({ grid }: { grid: QuadrantGrid }) {
  if (!grid.length) {
    return null
  }

  return (
    <Box flexDirection="column">
      {grid.map((row, y) => (
        <Box key={y}>
          {row.map((cell, x) => (
            <Text
              backgroundColor={cell[4] >= 0 ? hex(cell[4], cell[5], cell[6]) : undefined}
              color={cell[1] >= 0 ? hex(cell[1], cell[2], cell[3]) : undefined}
              key={x}
            >
              {String.fromCodePoint(cell[0])}
            </Text>
          ))}
        </Box>
      ))}
    </Box>
  )
})

/**
 * Renders a kitty Unicode-placeholder grid: each line is a row of U+10EEEE
 * cells whose foreground color encodes the image id. The actual pixels are
 * drawn by the terminal (the frame image is transmitted out-of-band by
 * `usePet`); this only emits the placeholder text Ink can measure as width-1
 * cells. Truecolor-only — the color must reach the terminal verbatim for the
 * id to decode, which Ghostty/kitty support.
 */
export const KittyImage = memo(function KittyImage({ color, placeholder }: { color: string; placeholder: string[] }) {
  if (!placeholder.length) {
    return null
  }

  return (
    <Box flexDirection="column">
      {placeholder.map((row, y) => (
        <Text color={color} key={y}>
          {row}
        </Text>
      ))}
    </Box>
  )
})
