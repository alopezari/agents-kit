# Checks in a browser

Use `agent-browser` from the shell (`agent-browser skills get core` explains it). Any other browser tool will do when it can't: what matters is the recording.

```bash
dir=$(~/.agents/bin/evidence --dir); b="agent-browser --session coupon"
$b open http://localhost:3000/cart && $b wait '#coupon'
$b record start "$dir/expired-coupon.webm" --cursor
$b fill '#coupon' EXPIRED && $b click '#apply' && $b wait '.notice-error'
$b screenshot "$dir/expired-coupon.png"
$b record stop && $b close
~/.agents/bin/evidence --add "an expired coupon shows an error" "$dir/expired-coupon.webm" "$dir/expired-coupon.png"
```

- Give each run its own `--session`, and close it at the end.
- Stop the recording before closing the browser, or the video is empty. Recording needs ffmpeg.
- Assert on the page, with CSS selectors and expected values (`text=` selectors don't work). `eval` prints JSON: decode it before comparing.
- After something that navigates, `wait` for what you read next.
- A video of a second or two is too fast to follow: add `--input-mode human` to the actions, and a `wait 400` between them.
- For content revealed on scroll, `scrollintoview` first, then take a screenshot of the whole view.
- Check a phone's width too (`set viewport 390 844`) when the layout changed.
