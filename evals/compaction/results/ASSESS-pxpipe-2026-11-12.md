# pxpipe in the compaction study — mechanism and recall measured (2026-11-12; recall 2026-12-25)

## What pxpipe is

[teamchong/pxpipe](https://github.com/teamchong/pxpipe) (MIT, ~7.7k stars) is a local proxy for
coding agents that cuts *input* tokens by re-pricing context instead of shrinking it: the bulky,
cacheable part of a request (system prompt, tool docs, older history) is rendered into dense PNG
pages in 5×8 Spleen bitmap glyphs and sent as image blocks. An image costs tokens by pixel area, not
by how much text it holds, so dense text buys several times more characters per token. The model
then reads its own history through the vision channel. Recent turns stay text; the current user
message is never imaged.

Its published claims, and their limits (from its own `README.md`, `FINDINGS.md`, `docs/NOT-OCR.md`):

- **Density**: measured on its own corpus, ~18.9 chars per vision-token (~4.7× a 4-chars/token text
  baseline) at production geometry; page = 1568×728 px ≈ 1,456 Anthropic image tokens for ~28k chars.
- **Reader-model gated**: `gemini-4-argon` reads dense pages at 15/15 exact hex and 100/100
  arithmetic; `gemini-3.6/.7/.8-flash` at 14/15; `claude-fable-5` at 13/15. Every later Claude
  release falls to 0–3/15, and `deepseek-v4.1-flash-1017` — **our own default reader** — scores
  **0/15 dense hex at 5×8** (8/15 only at a 14px profile that costs 3× the tokens).
- **Lossy in a specific way**: prose survives density because the language prior repairs it;
  identifiers corrupt, and misses are *plausible* (a wrong hash that looks like a hash), not garbled.
  Hence their bounded text "factsheet" of ~96 identifier tokens carried beside the pages.
- **Workload dependent**: wins on token-dense content (~1 char/token), loses money on sparse prose
  (~3.5 chars/token) — they ship a profitability gate. Savings also track *uncached* bulk.

## How it is wired into this study

`policies.py` gains `"pxpipe"`, `pxpipe_arm.py` implements it, `pxpipe_render.mjs` drives the
renderer. Three deliberate choices:

1. **The renderer is theirs, not a reimplementation.** `pxpipe_render.mjs` imports
   `renderDensePages` from a checkout of the upstream repo (`PXPPIPE_DIR`) through `tsx`. No
   third-party code is vendored into this repo, and pages are byte-identical to proxy output.
2. **Same structure as the shipping policy.** Head and protected tail stay verbatim; only the middle
   region that `current` summarizes is replaced — by pixels of that same region instead of a summary.
   One variable changes: summary text vs pixels of the same span.
3. **Pages are charged into `after_tokens`** (`after_text_tokens` + `after_image_tokens`), so an image
   arm cannot look free. `coverage_pct` records how much of the region was actually sent when
   `max_pages` binds.

Reader-model confound is handled with `EVAL_ANSWER_PROVIDER` / `EVAL_ANSWER_MODEL`, which force the
same route for *every* arm (answers and judge), so a paired `current` vs `pxpipe` run compares the
representation, not the reader.

## Results — the part that is measured (deterministic, no LLM calls)

Two real lineages from `state.db` (reconstructed with `scripts/reconstruct_lineage.py`), capped at
200K and 500K tokens. Region = what compaction collapses; text cost at the harness's 4 chars/token.

| transcript | cap | region chars | text tokens | pages | image tokens | chars/img-token | saving vs text | retained total (text+img) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| gist (2 sessions) | 200K | 590,167 | 147,541 | 22 | 31,136 | 19.0 | 78.9% | 78,826 (47,690 text) |
| gist | 500K | 1,681,961 | 420,490 | 61 | 88,480 | 19.0 | 79.0% | 141,380 (52,900 text) |
| pc2 (5 sessions) | 200K | 590,956 | 147,739 | 22 | 31,360 | 18.8 | 78.8% | 74,811 (43,451 text) |
| pc2 | 500K | 1,719,272 | 429,818 | 63 | 91,168 | 18.9 | 78.8% | 135,183 (44,015 text) |

Raw numbers: `results/pxpipe-2026-11-12/measurements.json`.

What this does and does not say:

- **The density claim holds on our traffic.** 18.8–19.0 chars per image token, ~79% cheaper than
  the same region as text. This is representation cost only.
- **Against our own compaction it is NOT the cheaper arm at equal structure.** At 200K the summary
  path retains ~51K tokens where the image arm retains ~75–79K, because the head and tail stay text
  either way and the pages ride on top: pxpipe re-prices *its* region, while our summary also
  shrinks the total. The image arm's only chance is recall per token, which is exactly what is not
  yet measured.
- **Fidelity side note**: dropped glyphs are negligible and benign — a variation selector, and C1
  control bytes (latin-1 mojibake) from one session's tool output. No identifier characters are
  dropped at this density; the loss, if any, is in the reader.

## Results — recall (measured 2026-12-25)

The recall half is now measured on the same two real lineages at the 200K cap, with one 15-question
bank per lineage and the same reader and judge for both arms. The reader lane is the existing
`opencode-go` subscription (`gemini-4-argon`, pxpipe's own 15/15 dense-page reader) called through
its native Google `generateContent` endpoint with `thinkingBudget=0`; the judge is
`opencode-go/deepseek-v4.1-flash`. No paid billing was added; `nous/z-ai/glm-4.6v` is still
unusable (`Invalid refresh token`), and the free vision lanes remain out (OpenRouter free VL SKUs
0/4, several now 429/504; OpenCode Zen free models return `FreeUsageLimitError`).

```text
lineage  policy   after_text  after_image  after_total  recall  scores
gist     current     54,809            0       54,809   93.3%  13x2, 2x1
gist     pxpipe      47,690       31,136       78,826  100.0%  15x2
pc2      current     50,109            0       50,109   86.7%  11x2, 4x1
pc2      pxpipe      43,451       31,360       74,811  100.0%  15x2
```

Raw artifacts: `results/pxpipe-2026-11-12/recall.json`,
`results/pxpipe-2026-11-12/recall-2026-12-25/<lineage>/{current,pxpipe}.json`,
`scorecard.json`, `eval_usage.json` and the versioned `questions-<id>.json` banks.

Method note and caveats:

- **Batched answer mode.** Each arm's 15 answers were elicited in ONE batched Gemini call carrying
  the post-compaction context once (pages + text for pxpipe; summary context text for current),
  with all 15 questions in the prompt; judge calls are independent per question. The runner's
  per-question loop would repeat a 40–93K-token prompt 15 times per arm and exceeds the Go
  subscription allowance in one window (the single-call cost was 1.29–1.53 allowance units for
  gist and 0.68–0.96 for pc2). Paired `current` vs `pxpipe` scores are therefore comparable to
  each other under batch mode, but are not guaranteed identical to per-question runner numbers.
  Batch answers/prompts are recorded in `recall-2026-12-25/<lineage>/*_batch_answers.json`.
- **Current summary model.** `EVAL_MODEL=anthropic/claude-fable-5` is not included in OpenCode Go
  (400), so the `current` summary call was pinned in-process to `deepseek-v4.1-flash`; retained
  size is 54,809 (gist) / 50,109 (pc2) rather than the earlier provisional 51,068. The earlier
  93.3% @51,068 reference is superseded by this clean paired rerun (paired arms share the same
  bank, reader and judge).
- **Dense-page read confirmed.** A one-page probe with known lines read 3/4 target lines
  byte-exact and recovered 4/4 key identifiers (minor word-space substitution on one line).
- **Cache prefix remains open.** Repeated native `generateContent` calls over the same 22-page
  prefix reported `cache_read=0`; the explicit `cachedContents` endpoint returned 404 behind the
  Go relay. Page renders are deterministic per region, but provider-side cache behaviour is not
  measurable on this lane yet.

What the recall numbers say:

- With a Tier-1 reader, imaging the collapsed region lost **no recall** on either lineage
  (100.0% vs 93.3% gist / 86.7% pc2 for the summary arm). The two gist current misses are a hedged
  path and an off-by-85 message count; the four pc2 current misses are all identifier-shaped
  (issue number, exact `wsl --mount ... --bare` command, plugin path, issue number).
- **No factsheet was needed on this bank** for `gemini-4-argon` — every exact-identifier question
  was answered at full credit from the pages alone. That does not retire the factsheet: it is
  insurance for weaker readers (pxpipe's own do-not-image list) and for denser/bigger banks.
- **It is still not the cheaper arm at equal structure**: 74.8–78.8K retained tokens vs 50.1–54.8K
  for `current`, because head and tail remain text and pages ride on top. pxpipe's win is recall
  per token *of the collapsed region*, not total retained tokens.

### Free readers do not read the pages — they invent them (2026-11-12 probe, still true 2026-12-25)

Before spending anything, the $0 OpenRouter vision SKUs were probed for verbatim read of four known
lines from a rendered page (exact-match grading, no judge):

| reader | exact lines |
|---|---:|
| `nvidia/nemotron-3.5-super-vl:free` | 0/4 (empty answer) |
| `google/gemma-4-31b-it:free` | 0/4 |
| `thinkingmachines/inkling-2-small:free` | 0/4 |

Worse than zero: the misses are fluent and plausible. Gemma produced `msg100 assistant: deploying
archival shards, calibrating` for a page line that reads `msg100 assistant: edited
evals/compaction/runner.py line 100; commit 3aafa9bb1a1e; error E100: cannot resolve symbol 'x100'`;
inkling repeated "the quick brown fox" over four different rows. This is exactly the failure pxpipe's
own `docs/NOT-OCR.md` predicts — a VLM has no per-glyph stage to fail loudly on, so an unreadable
page yields confident boilerplate rather than an error. It also means an image arm scored by a free
reader would measure the reader's imagination, not pxpipe: the recall comparison needs a Tier-1
reader. The 2026-12-25 run used `opencode-go/gemini-4-argon` (the same Tier-1 class; the `nous`
OAuth lane is down with `Invalid refresh token`, and paid OpenRouter lanes remain unused).

Open questions after the 2026-12-25 recall run:

1. ~~`current` vs `pxpipe` on the same two lineages, same 15-question bank, same reader, same
   judge~~ — **measured under batched-answer mode**: pxpipe 100.0% on both lineages vs current
   93.3% (gist) / 86.7% (pc2); no identifier factsheet needed for this bank with `gemini-4-argon`.
   Remaining: rerun the runner's per-question loop when allowance permits to confirm batch parity.
2. Repeated-compaction/cache behaviour is **still open**: our 2026-09-19 finding was that a stable
   prefix stays cache-warm and beats arms that re-bill context every turn. A page image is a
   *stable* prefix for the region it replaces, so the cache argument that sank the Jev arm may not
   apply here — but repeated native `generateContent` calls showed `cache_read=0` and the Go relay
   returned 404 for `cachedContents`, so provider-side caching could not be measured here.

## Verdict

**Adopt the arm, not the posture.** The measurement machinery is in the repo, the renderer is
upstream's own, the density half of pxpipe's claim reproduces on our traffic, and the 2026-12-25
recall run shows **no recall loss** from imaging at our density when a Tier-1 reader (`gemini-4-argon`)
reads the pages — 100.0% on both gist and pc2 at 74.8–78.8K retained tokens. The residual caveats
are real: the recall run used a batched single-call-per-arm protocol (per-question runner costs
exceed the existing subscription allowance), the `current` summary model was `deepseek-v4.1-flash`
(so tokens differ from the earlier 51,068 reference), and the cache-prefix question is unmeasured.
Do not wire pxpipe into Hermes compaction while the default reader is `deepseek-v4.1-flash` — it is
on pxpipe's do-not-image list (0/15 dense hex) and would read imaged context at 0/15 identifiers.

What is worth borrowing regardless, at zero risk: pxpipe's **profitability gate** (image only where
the density math wins) and its **bounded identifier factsheet** beside any lossy representation — the
same lesson our Jev scorecard reached from the other direction (the facts we lose live in
identifiers); on this bank `gemini-4-argon` recovered all identifiers unaided, so the factsheet is
insurance for weaker readers rather than a demonstrated need at 200K/our density.
