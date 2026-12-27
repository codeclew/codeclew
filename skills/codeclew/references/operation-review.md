# Review a Kotlin or Java operation

Use this optional, read-only review to check a documentation draft against
retained source. It runs offline with Python 3.11+ and the installed skill.
Set `SKILL` to the installed `codeclew` directory. From a prepared run, choose
one `OPERATION` prompt and substitute its actual slot name.

```sh
python3 -I -S "$SKILL/scripts/operation_review.py" inputs/page-prompts/operation-SLOT.txt
```

The helper prints a JSON report. It reads the prompt's local Kotlin and Java
ranges, citation aliases and prepared facts, including shared `factContext`
fields. It lists other local files in `skippedFiles` and excludes peer source.
Use the 0.16.0 page prompt directly. Other page types and newer compact packet
fields produce an error.

## Try a numbered excerpt

Pass the original path with `--source` and use `-` for standard input. Supply
one increasing line number per line, including blank source lines. The path
selects the syntax. Only the supplied text is read.

```sh
python3 -I -S "$SKILL/scripts/operation_review.py" - --source Shelf.java <<'CODE'
1 class Shelf {
2     int check(String input) {
3         if (Integer.parseInt(input) < 0) return 0;
4         audit(input);
5         return 1;
6     }
7 }
CODE
```

In `sourceFacts.facts`, look for `VALIDATION_WITH_CONVERSION`. Line 3 compares
the conversion result with zero. If that comparison is true, the visible
`return 0` bypasses `audit(input)` on line 4. The conversion's behavior on
invalid input remains open. In `callGaps.sites`, inspect `audit` for the
unexplained call. A question about the early exit points to lines 3 and 4.

## Use the report

- **Source facts** describe local syntax and conditional outcomes. Check each
  component's `site`, its text, any `cites` aliases and the fact's `unknowns`.
  Numbered excerpts supply line positions only. For Kotlin, an unqualified
  `require` or `check` can leave the consequence open. A message lambda can
  itself throw, so its exception type remains open too.
- **Call gaps** inventory visible sites. `EXPLAINED` means the helper identified
  an HTTP request shape. Check `reason` and `sourceWindow` for unresolved calls.
  A site alone leaves dispatch, completion, delivery and durability open.
- **Questions** cover all retained local excerpts, including neighboring
  methods and logging. Select only questions tied to the action and source
  lines under review. Send the author those questions with the relevant
  excerpts and uncertainties. Keep unrelated questions out of the draft.

Check `scope.mode` before attributing behavior to an operation. A unique
lexical match is a candidate. An ambiguous name, a missing declaration or an
unverified signature produces `ENTRY_UNBOUND`. Even a matching nonempty JVM
descriptor stays open. Use a numbered excerpt for local review in that case.
`RETAINED_EXCERPTS` covers the supplied code without selecting an entry.

Inspect `limits`, `cutoffs`, `insufficientEvidence` and `questionCoverage`
before drawing conclusions. For example, the validation projection shows
up to four actions per branch. Missing facts may reflect omitted source
or unsupported syntax. The report offers static evidence only, with
`runtimeProof` set to `UNAVAILABLE`.
