# Browser checks

Read by kit-validate step 4 before the first UI check. `$EV` is the branch's evidence directory (step 4).

Drive the browser with agent-browser, called directly (`agent-browser --help` and `agent-browser skills get core` for the syntax). Log in where a check needs it, assert on the DOM with explicit selectors and expected values, and screenshot every state a check asserts on as `$EV/<id>-<state>.png`. What earlier validations had to learn:
- Give the run its own session, `--session <name>` on every command, and end it with `agent-browser --session <name> close`.
- Use CSS selectors: `text=` selectors aren't supported.
- `eval` prints its result JSON-encoded (a string comes back quoted): decode it (`jq -r .`, `json.loads`) before comparing.
- After `open`, or a `click` that navigates, `wait` for what the next assertion reads (`wait <selector>`, `wait --url <pattern>`): the click returns before the new page has loaded.
- Set sizes with `set viewport <w> <h>`.
- For an SVG or content revealed on scroll, `scrollintoview <selector>` and then take a viewport screenshot (`screenshot <path>`): an element screenshot of it comes out blank.
- When a reload must see an edit, `open` the URL with a new query string (`?v=2`): `reload` can serve the cached page.

## Record every UI check

Once the page the check starts from is open:
1. Start the recording and put the check's id and case on the page, where the video and the screenshots show it:
   ```bash
   agent-browser --session <name> record start "$EV/<id>.webm" --cursor --contact-sheet-threshold 0.01
   agent-browser --session <name> eval --stdin <<'JS'
   (t => { const c = document.getElementById('kit-caption') || document.documentElement.appendChild(Object.assign(document.createElement('div'), { id: 'kit-caption' })); c.setAttribute('aria-hidden', 'true'); c.style.cssText = 'position:fixed;left:16px;bottom:16px;z-index:2147483647;pointer-events:none;background:rgba(17,24,39,.88);color:#fff;font:600 16px/1.3 system-ui,sans-serif;padding:8px 14px;border-radius:6px'; c.textContent = t })('C2 · Pay without a card (−)')
   JS
   ```
   A navigation clears the caption: run the `eval` again after it. `--contact-sheet-threshold 0.01` matters: the default, 0.05, skips a filled-in field.
2. Run the check's actions, assertions and screenshots.
3. Stop the recording with `agent-browser --session <name> record stop` before the next check starts and before `close`. A browser that closes first leaves a 0-byte video, and the validate stamp refuses one. The stop also saves `$EV/<id>.contact-sheet.png`: the frames that changed, with the changes boxed and timed.
4. Record a failed check again once its cause is known, as `$EV/<id>-paced.webm`, with `--input-mode human` on each action and `wait 400` after it: the default pace makes a video of a second or two, too fast to follow, and this is the one someone will watch. A fix makes it stale: the passing re-run is the evidence then.

In the report (step 5), a UI check's Evidence cell shows its contact sheet and links its video, `![C2 frames](/Users/me/repo/.git/agents/evidence-repo-feat~x/C2.contact-sheet.png) [video](/Users/me/repo/.git/agents/evidence-repo-feat~x/C2.webm)`, plus the paced video when it failed.

Recording needs ffmpeg, which `~/.agents/install.sh` installs. Without it `record start` fails, and the validate stamp refuses a PASS or FAIL row with no video: run `~/.agents/install.sh`, then the checks.

With agent-browser missing, the UI checks are NOT RUN, with `~/.agents/install.sh` as the step to run them (it installs agent-browser, its Chrome and ffmpeg). Use playwright-cli only for a check agent-browser can't do, with `PLAYWRIGHT_MCP_OUTPUT_DIR="$EV/playwright-cli"` set (it writes `.playwright-cli/` into the current directory otherwise), and name that check and why in the report. Don't drive a browser through an MCP or add an AI layer on top (`agent-browser chat`, Stagehand and the like): you choose the selectors and judge the results, and a check has to be a reproducible script whose evidence lands in `$EV`.
