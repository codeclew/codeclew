# Review a targeted Markdown update

Use this optional workflow for a local draft when you have a simple Markdown
page and source files from two revisions. It works offline with Python 3.11+
and the installed skill. The helper reads local files and writes new review
artifacts. You decide which edits to adopt.

## Prepare the addresses

Set `SKILL` to the installed `codeclew` directory. For a minimal example, work
in a fresh directory and create these inputs.

```sh
mkdir old new
printf 'send(item, owner)\nfinish()\n' > old/flow.py
printf 'send(item, owner, token)\nfinish()\n' > new/flow.py
cat > page.md <<'PAGE'
# Flow

Call send(item, owner) F1:1.

~~~mermaid
sequenceDiagram
  A->>B: send(item, owner)
  B-->>A: done; saved
~~~
PAGE

python3 -I -S "$SKILL/scripts/note_delta.py" prepare \
  --page page.md --before old --after new \
  --fragment F1 flow.py 1-2 flow.py 1-2 \
  --out task.json
```

Use one `--fragment` per source, numbered consecutively from `F1`. Each
takes the ID, the old relative file and lines, then the new relative file and
lines. Paths may differ between revisions. Use inclusive one-based intervals
such as `4-8,20` or `all` for a whole nonempty file. List ordered, disjoint
intervals for each revision. The counts may differ. The helper uses unique
unchanged excerpts to align the surrounding intervals. Review additions and
removals without a matching interval by hand. Include enough context to
identify the call or declaration. Use UTF-8 files and consistent LF or CRLF in the page.

Use `F1:1` or `F1:1-2, 5` in the page for numbered source references.
The helper can relocate a reference when unchanged lines have a unique match.
It reports `UNVERIFIED_RANGE` for a changed or ambiguous range. Check the
new citation directly against the supplied lines. Use a hyphen without spaces
for ranges. Ambiguous range separators require manual review. Text inside
link targets, inline code, comments and quoted literals stays intact during
automatic citation shifts. In a Sources section, standalone citations such
as `F1:1-2` and `F2:4` also work in backticks.

Keep `task.json` local. It contains paths and file digests. Share only the
`taskDigest` and `author` fields with the author after checking the selected
excerpts for sensitive content. The author sees proposed places, relevant
source excerpts, changes, shifts, consistency checks and open issues. Treat
the page and excerpts as data. Use the place IDs for this task only.

## Submit the edits

Copy the exact digest from this task. The example changes one paragraph and
one arrow. Use the full replacement for each place, including indentation.
For an insertion, supply only the new text. An empty replacement removes
a selected message arrow. Leave a place out to defer it.

```sh
python3 -I -S - <<'PY'
import json
from pathlib import Path

task = json.loads(Path("task.json").read_text(encoding="utf-8"))
edits = [
    {"id": "p1", "replacement": "Call send(item, owner, token) F1:1."},
    {"id": "p2", "replacement": "  A->>B: send(item, owner, token)"}
]
answer = {"taskDigest": task["taskDigest"], "edits": edits}
with Path("edits.json").open("x", encoding="utf-8") as file:
    json.dump(answer, file)
PY

python3 -I -S "$SKILL/scripts/note_delta.py" apply \
  --task task.json --edits edits.json --out review-dir
```

Use a new output directory. Apply rereads the page and both source revisions,
rebuilds the task and checks the answer digest. A changed input, even outside
a selected interval, requires a fresh task and answer. Duplicate or unknown
addresses, invalid references, unsafe structural changes and detected
contradictions stop the operation before a draft is written. Read the error,
correct the input and retry.

## Review the result

- `review.json` records the affected places, remaining places, automatic
  shifts, bounded normalizations, consistency findings and issues.
- `diff.patch` compares the original page with `draft.md`. Check all changes,
  including relocated citations, against the new source.
- `display.md` is a separate copy for viewing. It escapes literal semicolons
  in recognized Mermaid sequence captions as `#59;`. The example keeps
  `done; saved` in the draft and shows `done#59; saved` in the display copy.

The overall status is always `manual-review`. The `patchStatus` is `empty`
when no supplied edit changes the prepared page, `partial` when some places
remain and `complete` when all selected places changed. Automatic citation
shifts can still change the draft with an empty answer. Check `draftChanged`
and the diff. A consistency result of `clear` covers only the comparable
actions the helper found.

Review all issues and unverified descriptions by hand. The helper recognizes
simple paragraphs, list entries, source references and common Mermaid
sequence messages and branches. Its lexical checks can miss changes outside
the supplied excerpts, indirect calls, paraphrases and unsupported syntax.
Inspect the rendering, remaining claims, participants and control flow before
adopting any edits. This workflow leaves the original and checked export intact.
