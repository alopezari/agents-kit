# PHP checks inside WordPress

Read by kit-validate step 4 before writing the first PHP check. `$EV` is the branch's evidence directory (step 4).

Save the script as `$EV/checks/<id>.php` (`~/.agents/bin/reports save check <id>.php <file>`, with `<file>` a draft kept outside the working tree, where a file counts as part of the change, or left out to pipe the text in) and pipe it to `wp eval-file -` inside the container, so nothing lands in the working tree (the script must start with `<?php`). Run it through `~/.agents/bin/evidence-video` like any check, the pipe inside `bash -c '...'`. Give it a small helper and one line per check:

```php
function check( $id, $ok, $detail = '' ) { echo ( $ok ? 'PASS ' : 'FAIL ' ) . "$id $detail\n"; }
```

Call REST routes with `rest_do_request()` and read secrets with the app's own accessors, never by echoing them.
