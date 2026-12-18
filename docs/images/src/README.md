# Sources of the hand-drawn figures

Five figures in the main README are drawn by the pages in this folder and rendered to PNG by a headless browser:

| Figure | Page | Page size |
|---|---|---|
| `docs/images/agent-environment.png` | `agent-environment.html` | 1280 × 940 |
| `docs/images/agent-loop.png` | `agent-loop.html` | 1280 × 784 |
| `docs/images/how-it-works.png` | `how-it-works.html` | 1280 × 646 |
| `docs/images/results.png` | `results.html` | 1280 wide; the height follows the data (462 with one group of bars) |
| `docs/images/intel-arc.png` | `intel-arc.html` | 1280 × 612 |

The pictures are rendered at twice the page size (2560 px wide).

## Render

1. **The font.** The lettering is [Shantell Sans](https://github.com/google/fonts/tree/main/ofl/shantellsans)
   (SIL Open Font License 1.1). It is not kept in this repository (1.3 MB). Download the variable font
   `ShantellSans[BNCE,INFM,SPAC,wght].ttf` from that folder of `google/fonts` and save it here as
   `docs/images/src/fonts/ShantellSans.ttf` (`fonts/` is ignored by git). A page that cannot load it draws nothing
   and the render fails with a message saying so.
2. **The browser.** `cd frontend && npm install` provides `playwright-core`, which drives the Edge or Chrome already
   installed on the machine.
3. From the repository root:

   ```bash
   node docs/images/src/render.mjs docs/images/src/agent-environment.html docs/images/agent-environment.png
   node docs/images/src/render.mjs docs/images/src/agent-loop.html docs/images/agent-loop.png
   node docs/images/src/render.mjs docs/images/src/how-it-works.html docs/images/how-it-works.png
   node docs/images/src/render.mjs docs/images/src/results.html docs/images/results.png
   node docs/images/src/render.mjs docs/images/src/intel-arc.html docs/images/intel-arc.png
   ```

   A third argument sets the scale (default 2). Anything a page reports with `console.error` fails the render:
   the pages use it for a line of text that is wider than the room it has.

To look at a page while changing it, open the `.html` file in a browser.

## Change

- **`results.html`**: everything shown comes from the `DATA` object at the top. A group is one chart: a heading,
  its bars (`label`, `value` from 0 to 100, `color`, and `strong` for the one to notice) and a note under the axis.
  Add a group for another benchmark and the figure grows downwards; the cards on the right (`facts`) stay centred
  beside it. Use measured numbers only, and name the questions and the model in the note.
- **`agent-environment.html`**: the positions are worked out in `draw()`, section by section (the question, the
  workbook, the chatbot on its own, the notebook, the two lines under it). Every figure in it comes from one real
  run on a published income statement; change them together or not at all.
- **`how-it-works.html`, `agent-loop.html`, `intel-arc.html`**: each says in plain words what a block diagram of the
  main README said: the journey of one workbook, the agent with its five groups of tools, and the workstation with
  its two cards. The positions are constants in `draw()`, section by section. The names and numbers in them (15
  tools, the model, 37.5 GB, 86 tokens per second, 2.3 to 6.2 s) are the main README's: change both together.
- **`lib.js`**: the drawing helpers all the pages share (boxes, arrows, ticks, text), on top of
  [rough.js](https://roughjs.com) 4.6.6, which is bundled here as `rough.js` with its MIT licence in
  `rough.LICENSE.txt`.
- **`kit.js`**: what those three pages share on top of `lib.js`: text that reports when it is too wide (`fit`,
  `para`), stickers, two-headed arrows, and the small drawings (the robot of `agent-environment.html`, a workbook, a
  table, a database, a screen, a cloud, a padlock, a graphics card).

Conventions that keep the figures readable in the README, where an image is shown about 880 px wide: a page
1280 px wide, no text under 19 px, headings 24 px or more, a white background, and few words.
