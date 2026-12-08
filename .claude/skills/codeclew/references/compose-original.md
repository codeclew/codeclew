# Compose-original pages: initial and update

## Frozen source to reviewed pages

For broad generate/update requests, follow this path. Preserve the complete
original question; outputs below live in existing author notes/originals, not a
new planner, ledger or evidence store. Load technical references only when needed.

| Step | Do / output | Read when needed |
| --- | --- | --- |
| 1. Admit | Retain the question and exact root/service/snapshot; reuse frozen evidence. Register/capture only if no usable evidence exists. | [Acquisition](service-documentation.md#start-or-recover) |
| 2. Cover scope | Map requested HTTP/Kafka/scheduled/internal starts, data, contracts, egress and settings to intended pages in your notes. | [Discovery below](#discover-and-read); [threads](thread-preparation.md) |
| 3. Read | Batch consequential bodies/types/configs; finish continuations. Obtain real handles or a specific blocker/next action. Available-but-unread is unfinished. | [References](#retained-source-references); [parts](source-read-parts.md) |
| 4. Author | Write originals: entry→thread/sequence, individual fields/aliases, request/response/error/message shapes, effects and external identities. DataFlow only if requested. | [Original format](#original-pages-and-completion); [HTTP closure](http-reader-closure.md) |
| 5. Self-check | The same author compares the actual draft with the original question and read input; repairs entries, branches, fields, settings and effects; reconciles HTTP inventory ↔ endpoint pages/handler sequences before DONE. | [Scope completion](#requested-scope-completion); [same-author closure](http-reader-closure.md#same-author-closure-before-finalization) |
| 6. Export | Compose/bind once; finalize checked HTML with local Sources. Preserve originals, manifests/index and full export. | [Commands](#original-pages-and-completion); [footer](../examples/markdown-renderer/README.md#checked-local-sources-footer) |
| 7. Read as user | Open pages/links at desktop and narrow widths; explain inputs, changes, returns and effects without code. Only then report scope completed or the retained blocker. | [Reader checklist](task-oriented-readers.md) |

No second author/critic is required by this default path. Self-check is not native
review approval, source authority or semantic proof from a helper. Bounded Q&A retains answer/evidence JSON; durable pages use this same route.

For independently rendered services, use the optional
[docset/process navigation](../examples/markdown-renderer/README.md#independent-docsets-and-process-filters)
when requested; it adds links/filters, never evidence or a mandatory shared root.

## Repair at the failed step

| Situation | Exact next action / reference |
| --- | --- |
| Native catalogue/render substituted for human pages | Return to originals, then `page_citations.py compose` and `reader_export_check.py finalize`; use the complete [invocations](#original-pages-and-completion). `compose-original` is not a CLI command. |
| Wrong Git mapping input | Human bind/finalize uses service-keyed `--repositories`. [Formats](library-sources.md#checked-sources-footer-for-human-pages). |
| Missing root/closure or partial export | Preserve originals; restore the complete supported root/closure. HTML alone is not evidence. [Recovery](service-documentation.md#start-or-recover). Use a new output directory, not an overwrite. |
| CAS `WW_CONFLICT` / stale Work after catalogue edit | Reconcile current declaration and `currentInputDigest`, retry with `--expected-input-digest`; then recompose ORIGINAL_CAPTURE and use its returned snapshot for new Work. [Recipe](service-documentation.md#preserve-collected-external-information). |
| Library SOURCE failure | Keep status/ref/scope; ROW matching differs from RECORD revision checks. [Boundary and safe next steps](library-sources.md#library-reads-and-citation-helper-boundaries); no relabelling/recapture bypass. |
| External report ref is not a cite-handle | Retain the report/Work and unverified authority; do not fake SOURCE or remove substantive annotations for a pass. [Current limitation](service-documentation.md#preserve-collected-external-information). |
| Scope still open despite proof/render PASS | Repair the missing read/explanation in originals; [completion](#requested-scope-completion) is reader-level, not an exit code. |

## Discover and read

Resolve one installed CODECLEW_SKILL_DIR/CLEW and exact saved snapshot. Keep a
running task on its admitted runtime. A skill-only delta is not a release.
A copied HTML directory/bindings manifest is not a frozen root: complete supported
recovery includes its object closure and required Work state. Do not reconstruct
proof from HTML or silently recapture.

Source facts MUST come through supported APIs. Use the supplied frozen root;
do not clone it again. Failure is not permission to bypass clew with shell/file
tools on target source, GitHub/web/raw URLs or private-store/cache access, unless
the user explicitly authorizes that fallback. This is agent guidance, not
OS/filesystem sandbox enforcement. Ordinary product implementation follows its
repository workflow. Read saved helper artifacts through the supported inspector.

Choose discovery from the retained capture's supported inventory. The file route
below requires a registered `SOURCE_SCOPE`; it is not the entry route for every
compiler-backed service. Native packet `selectionGuidance`, when supplied, reports
`sourceInventoryAvailable` and `availableKinds`. A compiler Work without SOURCE
inventory still retains declarations, thread context and their source references.

For that compiler Work, prepare ordinary service Work on the same saved snapshot
and use the existing [thread inventory/context reads](thread-preparation.md):

```sh
CLEW docs work prepare --root ROOT --subject service:SERVICE --snapshot SNAPSHOT --input REQUEST_JSON
CLEW docs work read --root ROOT --work WORK --input SELECTION_JSON
```

Write REQUEST_JSON as:

```json
{"schema":"codeclew-documentation-work-request/1.0","audience":"Service documentation","maxItems":100,"maxBytes":49152}
```

Start SELECTION_JSON with
`{"query":{"kind":"THREAD_INVENTORY"}}`; for each requested returned
`rootDeclarations` ID, use
`{"query":{"kind":"THREAD_CONTEXT","symbolContains":"EXACT_DECLARATION_ID"}}`.
Finish each query's pagination and inspect omissions. Use ordinary `docs work
read` for these context queries; `read-batch` accepts bounded SOURCE selections,
not THREAD_CONTEXT queries. Follow returned declaration/source references, read
their exact SOURCE IDs, then use [read-sources below](#retained-source-references)
to obtain the ordinary citation sidecars. For relevant declarations outside a
selected thread, use bounded SYMBOL queries and returned dependency/source
references. Before recording an evidence gap, follow known available references
needed to explain data shapes, contracts, configuration and effects. Missing file
inventory does not make that retained evidence unavailable; available-but-unread
evidence remains unfinished work. Preserve compiler/provider boundaries and actual
unavailable evidence; fragment delivery does not establish whole-file coverage.
Do not retry file inventory with altered metadata or recapture the service to make
this route work. Both routes continue to the same human-page compose/bind/finalize
workflow.

For Work with registered SOURCE file inventory, use:

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/evidence_packet.py" discover-files --clew CLEW --root ROOT --service SERVICE --snapshot SNAPSHOT --prepare-work --page-items 100 --output-dir DISCOVERY
```

Inspect returned file metadata and coverage, then write an explicit selection
array `[{"file":"RETURNED_PATH"}]` covering the requested task. No fixed file
allowlist or semantic pruning is implied. The helper drains native pages; failed
reads and unresolved/omitted coverage remain visible. For routine inspection
against context already received intact, use the existing repeat-reference option:

The `--whole-files` example requires exact complete files retained by
SOURCE_SYNTAX capture. File grouping alone does not establish complete original
files. Omit the flag for fragment-only captures.

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/evidence_packet.py" read-files --clew CLEW --root ROOT --service SERVICE --snapshot SNAPSHOT --packet DISCOVERY/packet.json --selection FILES_JSON --whole-files --output-format metadata --output-dir READ
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/author_citations.py" inspect-grouped --manifest READ/citations.json --request VIEWS_JSON > grouped.json
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/author_citations.py" display-grouped --input grouped.json --against RECEIVED_CONTEXT.txt --prior-complete
```

Metadata delivery saves the full packet, source bodies, original handles and
receipts without displaying bodies twice. VIEWS_JSON is an author-selected array
of `{"file":"RETURNED_PATH"}` or exact `startLine`/`endLine`, optionally `cite` for
an ambiguous file. It returns verbatim original views, not new evidence. Missing
whole-file proof refuses; no fallback or inferred whole-file coverage. Existing
declaration read, source-union, reuse-read and full inspect remain available.

For fragment-only Work, omit `--whole-files`: the ordinary `read-files` and
`read-sources` routes batch exact retained SOURCE rows by default. They pool
file-navigation pages and groups of up to eight SOURCE references across files.
The installed native `docs work read-batch` loads immutable Work once for up to
64 ordinary bounded page selections; original page budgets, cursors, ledger
receipts and per-selection errors remain intact. An explicit size omission uses
the existing source-part recovery. Unknown or missing members refuse instead of
silently becoming complete, and fragments do not become whole-file evidence.
SOURCE groups explicitly request `projection: "SOURCE_ROWS"`; native pages label
this as `selectionProjection: "SOURCE_ROWS"`. This projection returns the original
service coverage and selected SOURCE rows without retransmitting retained
operations or gaps. It establishes selected fragment delivery only. Read process
context and retained gaps separately before describing whole-service behavior.
Omitting this projection preserves ordinary context rows and their receipts.
Projection-specific cursors and receipts cannot be interchanged.

Native bulk stdout stays unchanged. Citation sidecars address exact pages inside
it and validate row membership, scope, text/record digests, authority and occurrence
against the original bindings. Complete prior source-part manifests remain valid.
`--native-batch-size 1` uses separate page invocations; adding
`--source-batch-size 1` selects the legacy part-only acquisition for a bounded
comparison. Metadata output changes presentation, not the acquired evidence.
Before a large retained read, measure a representative and a larger owned sample;
count launches, elapsed acquisition and validation, including metadata and any
part recovery. A smaller launch count alone does not establish practical time.
The explicit `--page-items 100` above prepares a new Work on the same retained
snapshot with larger item capacity; it does not capture source or change the
49,152-byte page bound. An existing Work keeps its original page capacity.

For direct native use, pass `docs work read-batch --root ROOT --work WORK
--input BATCH_JSON` with this envelope and exact returned references/paths:

```json
{"schema":"codeclew-documentation-work-batch-request/1.0","selections":[{"references":["RETURNED_SOURCE_REFERENCE"],"projection":"SOURCE_ROWS"},{"query":{"kind":"SOURCE","projection":"NAVIGATION","file":"RETURNED_PATH"}}]}
```

Each result echoes its selection and contains `page` or `error`. Each selection
returns one ordinary page; follow every `page.nextCursor` with the same selection.
The helpers pool these continuations and preserve unresolved results explicitly.

## Retained source references

To discover retained contracts without file inventory, use ordinary `docs work
read` with `{"query":{"kind":"CONTRACT"}}`, continuing pagination and inspecting
omissions. Returned dependency rows expose their original `sourceIds` and
`sourceReferences`; use those exact Work-local references below. A global SOURCE
ID returned by `docs context` alone is not a Work-local reference.

For compiler static files, Work query `{"kind":"RETAINED_RESOURCE","projection":"NAVIGATION"}`
accepts `file`/`fileContains` without SOURCE_SCOPE. Follow `fullRecordReference`
below; RAW returns retained text, not resolved settings.

For compiler declaration/thread source, or contracts/configuration exposed by a
native dependency's `sourceReferences`,
read the returned reference through `docs work read` to obtain its exact SOURCE
ID. It need not be a SYMBOL or belong to the file-inventory profile. Select
`[{"sourceId":"RETURNED_SOURCE_ID","sourceReference":"RETURNED_REFERENCE"}]`:

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/evidence_packet.py" read-sources --clew CLEW --root ROOT --service SERVICE --snapshot SNAPSHOT --work WORK --selection SOURCES_JSON --output-dir READ
```

This route re-reads native reference pages and verifies complete source parts,
including explicit size-omission recovery, then writes ordinary `citations.json`
for the same inspect/compose/bind/finalize commands. It accepts IDs/references,
never imported context JSON; Work/snapshot/service/revision must match. Original
authority, occurrence and file/line metadata remain intact. Selection completeness
does not enumerate every source or prove whole-file capture, compiler semantics
or runtime conformance. `--output-format metadata` and `--source-union` keep their
existing meanings; prior-packet reuse is not part of this route.

For a supplied engine-retained `SOURCE_NATIVE` packet, import its registered
bytes without recapturing the repository or converting them into Work handles:

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/author_citations.py" import-native --input PREPARED_PACKET_JSON --clew CLEW --root DOCS --output-dir NATIVE_READ
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/author_citations.py" inspect-grouped --manifest NATIVE_READ/citations.json --request VIEWS_JSON --clew CLEW --root DOCS > grouped.json
```

Import emits compact file/citation metadata; inspect only needed files or exact
line ranges, then use `display-grouped --input grouped.json --clew CLEW --root DOCS`
for plain source. The full prepared context is retained locally and not replayed
to the author. Use the real returned cite handles in original fragments.
Compose stays unchanged. Bind/check/finalize/export accept both Work and native
manifests on the same page; repeat `--manifest` and explicitly pass the trusted
`--clew CLEW --root DOCS` when any native manifest is present:

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/reader_export_check.py" finalize --compose-root COMPOSE --manifest WORK_READ/citations.json --manifest NATIVE_READ/citations.json --renderer-command RENDERER_JSON --clew CLEW --root DOCS --output-dir FINAL
```

Every consuming process reloads the native evidenceSet through supported
same-snapshot `docs evidence compare-source --include-context` and checks exact
native records, not saved receipts or edited JSON. The supplied launcher/root
are the caller's trust anchor; manifests never choose an executable. Missing
engine objects or mismatched bytes, identity, ticket, repository configuration
or revision refuse. Validated reloads may be shared within one process only.
The current service definition must still match the snapshot's analysis
configuration; a changed definition refuses rather than guessing a repository.

Native sidecars preserve `SOURCE_NATIVE`, bytes-only authority, binding service,
repository, revision, Git blob/range, text digest and evidenceSet. They contain
no invented Work/sourceReference. A compiler file-comparison `UNKNOWN` can
coexist with exact registered native bytes; the full comparison remains in the
sidecar and is not an unchanged-behavior or compiler-completeness verdict.
One binding service is supported per native manifest; use separate supplied
packets for other services. Native source-union is unsupported. Explicit link
presentation may use the same bound repository, never reassign its identity.
No import or checked export establishes semantic truth, execution or publication
approval, and human prose remains separate from these metadata sidecars.

`display-grouped` rechecks the saved result against its original manifest and
shows verbatim code with file/line/raw-citation headings and source gaps; the full
JSON/proof stays unchanged. No display script or JSON-schema investigation is
needed. When that delivery premise is known, use `--against` as above rather than
displaying the same source again merely to recover its location or handle. Repeat
`--against` for separate intact deliveries. If prior delivery is unknown or
incomplete, omit both flags: default output is complete. Only identity-linked
fenced bodies match; changed/partial/unknown/truncated prior content keeps the
full body. This is your display premise, not proof a model read or understood it.
Use `--reread` for full text even with `--against`. Keep enclosing output limits
sufficient; optional prior references do not make incomplete delivery complete.

## Complete delivery and retained IDs

Deliver intact source groups; keep verbose evidence identities and resource inventories
in sidecars. Size the enclosing response, including nested output, labels and
JSON escaping, against its actual budget; a child limit does not enlarge its
parent. Safe batching is allowed. Keep bodies/lines intact when they fit; split
only oversized results at meaningful boundaries with explicit continuation.
Save grouped results unchanged; show decoded verbatim code with short file/line/
cite headings. Use ordinary output tools, not a new transport or fixed byte cap.

Read a supplied compact range map before a routine source fetch. Distinguish
available, prepared and actually delivered content. Mark a context group received
only after all its parts are visibly complete; a truncation marker leaves the
missing portion open. Recover the exact missing part/range. File existence,
helper success or an accurate sidecar alone does not prove complete delivery.
Short author notes suffice; no delivery database is needed.

Use `inspect-grouped` for additional ranges or an unresolved question, and also
when deliberately revisiting evidence. Identical ranges may share a returned
fragment; distinct file/revision/authority identities remain separate. Do not
fetch a whole source again merely to find a cite or location already in the
lookup map. Intentional rereads and author-local materialization remain allowed;
there is no single-read rule or semantic restriction on available resources.

Write page-to-source choices with stable page-local IDs and the exact returned
handles in `evidence`. Existing compose/bind/check helpers expand immutable
provenance: do not type its unchanged source records or print an entire generated
`sources.json` for routine validation. Keep full artifacts inspectable; check a
specific association through its stable ID when needed. Already authored Markdown
can use the existing manual selector route without rewriting it into fragments.

Full reader scope, consequential source distinctions and the final complete
source-to-document/document-to-source self-review remain required. Use the
existing full finalize/export/link/binding checks after that review. A material
page/source/renderer change requires the relevant check again; retaining IDs or
reading smaller carriers is not a substitute for review or final verification.

Use the full reader request to choose evidence. Follow referenced configuration,
contracts, resources and helpers when their contents change the explanation:
a retained file is not a read file. Use supported reads and retain their manifests.

In those inventories, distinguish bulk example payloads from descriptive resource
metadata. Read relevant notes about data origin, defaults, units or interpretation
before explaining that data or behavior. Small explanatory metadata can matter
even when large examples need only bounded inspection. Use descriptions and
references to choose; size alone does not establish relevance. Available-but-unread
resources are not understood evidence; reading every bulk example is not required.

When first explaining behavior, data roles and consequences, preserve source
conditions and boundaries that change what the reader should understand: what
results, when an action happens or is skipped, and what failure changes. Keep
confirmed errors, retries and asynchronous or completion boundaries distinct;
do not collapse outcomes into a generic statement. Explain each material
distinction once, linking to it elsewhere; keep incidental implementation
mechanics out of reader text.

Do not replace requested explanations with machine evidence or the author report,
or unknown/not-established inventories. Never use prior prose as source evidence.
Preserve the original clew bindings, revision/file/ranges, handles, failures and
SOURCE/compiler/runtime distinctions; extend evidence when explanations expand.
Packet consistency does not authenticate a bundle or prove completeness/truth.
Keep consequential uncertainty in the explanation and full provenance for agents,
without repetitive disclaimers or reviewer checklists in human pages.
When the retained source contradicts the draft, rewrite the contradicted visible
claim before READY; adding a generic caveat does not repair the claim.

## Requested-scope completion

Before DONE the author compares the original question, read input and actual pages,
then repairs originals. No mandatory second critic; this is not native approval.
For broad service/process scope account for:

- Purpose, responsibilities and reading order.
- Every requested trigger/thread through consequential helpers, branches, effects,
  errors and outcomes, including supported continuations.
- Domain concepts and individual field meanings: source identifiers, types,
  nesting/requiredness and evidence-backed aliases with distinct representations.
- Ingress/request/response/error contracts; source shapes are not published wire proof.
- Egress grouped by external identity/operation: known method/path/topic, config
  key/default and supplied address/profile. Unknown host does not erase a known
  logical operation; declared and observed authority remain separate.
- Errors beside steps and links to populated process/domain/contract/dependency
  explanations. DataFlow only when asked.

Available-but-unread or unexplained supported inputs remain work. Keep genuine
unavailable evidence/unknown runtime facts explicit. Do not narrow a broad request
to one handler or hide essential explanation in source disclosures. Catalogue,
GAP, render or proof PASS is not semantic completeness.

Open local HTML at desktop/narrow widths and follow links using the
[reader checklist](task-oriented-readers.md). Preserve originals/bindings and the
complete export for independent review; private output stays local. Concise page
requests stay concise; this is not a universal page template.

## Original pages and completion

For preselected factual schemas/storage declarations that must survive authoring,
use [mandatory retained declaration components](declaration-components.md).
Their typed placement and independently pinned ticket/digest are separate from
the ordinary authored fragments below; never transcribe their cell values.

Use this route for author-local linear, disjoint text/evidence fragments:

```json
{"pages":[{"page":"guide.md","fragments":[{"text":"# Guide\n\n"},{"text":"[Next page](domain.md)\n\n"},{"id":"effect","text":"Explanation.\n","evidence":["RETURNED_HANDLE"]}]}]}
```

Plain headings and navigation use only `{text}`. Substantive bound fragments use
`{id,text,evidence}`: `id` identifies a claim and `evidence` lists its returned
handles. Including either `id` or `evidence` requires both, even for a Markdown
link. Changing Markdown syntax does not repair a missing annotation field.
`UNPAIRED_COMPOSE_ANNOTATION` reports the page, zero-based `fragmentIndex`, JSON
pointer and missing field. Choose the appropriate fragment form explicitly;
the helper never removes annotations or invents evidence.

For updates, read current result paths for the author root, original, authored
root, checked index, manifests, renderer, export and receipts. Resolve relative
paths under their recorded root; no journal dump is needed. Keep all current
pages and stable page-local IDs. Reconcile human Markdown edits into the original
first; never replace them from a stale copy.

Before drafting, choose a reader structure appropriate to the question and saved
evidence. Keep concise pages concise; a short overview needs no mandatory template.

- Overview: purpose, responsibilities, inputs/outputs and useful next pages.
- Domain data: authored GFM tables for comparable named fields, one conceptual
  value per row. The Field column contains the exact evidenced source/code
  identifier, in code formatting and original casing. Put translations and business
  labels in the meaning/use column, not in place of identifiers. Keep evidenced
  code/DTO/storage aliases together (for example, `place_id` → API `id` in one
  cell), without duplicate rows. If an identifier is unavailable, explain that
  limit in prose instead of guessing a name. Explain evidenced meaning, units,
  time interpretation, nullability and use; a name alone is not a definition.
- Processes: trigger/input, ordered work, consequential branches and outcomes.
  Show what changes or is sent, when a branch happens or is skipped, and what
  failure, retry, completion or commit/acknowledgement changes. Use titled branches
  and concise outcome comparisons where useful, without a universal stage count.
- HTTP/integrations: direction, endpoint/topic, payload/result and important
  errors/timeouts. Distinguish declared contracts from visible runtime behavior.
  For HTTP scope, follow [endpoint and explanation closure](http-reader-closure.md):
  inventory every method/path, give each a handler-started page/sequence, and
  resolve consequential constants, predicates and flag key/default/provider refs.
- Presentation: use meaningful headings, short paragraphs, numbered ordered work,
  bullets for parallel alternatives and tables for comparable items. Long pages
  benefit from local contents links. Keep primary behavior and key failures visible;
  disclosures can hold detailed schemas/configuration. Avoid dense tables that
  split identifiers into arbitrary letter fragments; combine related labels or
  choose a simpler structure. Do not impose character caps or forced tables.

Fragments concatenate literally. Author explicit paragraph boundaries between
independent prose blocks; keep adjacent table rows and retained components intact.
Never add blank lines between every fragment, guess structure from arbitrary
paragraphs or transcribe retained component values. Preserve every claim's source
associations through the existing compose/bind/export workflow.

The original is the authoritative input. Generate Markdown with the supported
compose command; do not maintain a separate final Markdown draft. Review the
actual compose/render output. A table/list-to-prose transition needs an explicit
block boundary; adjacent table rows do not. For example, the last row ends with
two newlines before the next prose fragment:

```json
{"text":"| Field | Meaning |\n| --- | --- |\n"}
{"id":"identity","text":"| `id` | Event identity. |\n\n","evidence":["RETURNED_HANDLE"]}
{"id":"commit","text":"Commit precedes acknowledgement.\n","evidence":["RETURNED_HANDLE"]}
```

Before finalization/READY, self-check request-to-source-to-reader meaning using
the existing entry/body/resource inventory and your draft: can a reader locate
what arrives, what changes, what is returned/sent and what happens on failure
without decoding a long block? Check claims against source; preserve qualifications
that change behavior and correct omissions/contradictions without inventing missing
facts or duplicating aliases. A heading or citation alone does not establish meaning.
You perform this review; no extra model, critic stage, semantic lint or separate
report is needed. Keep proof metadata and review bookkeeping outside reader prose.
In debug work, retain observable inputs, outputs and check evidence outside published
pages; do not request or publish hidden reasoning. Intentional rereads remain allowed;
smaller input is not proof of completeness.

When saved connected metadata is available, consult its optional
[structural self-review](connected-computation.md#saved-structural-self-review)
after drafting. Revisit referenced source and correct omitted meaning before READY;
keep the technical review out of reader pages. The full question and resource
inventory still control scope; review rows do not certify completeness.

Write original/edits as literal UTF-8 data with the runtime's existing file/edit
tool (for example apply_patch); let its argument serializer carry the data.
When a working original/edits file already exists, patch its changed portions
instead of resending the whole file. Preserve untouched fields, IDs/evidence and
base/version, and earlier accepted artifacts. Rewrite fully when needed; keep the
same review and compose/update/finalize checks.
Do not embed prose in executable JS/Python/shell templates or change code ticks
and readable content to escape a carrier. Preserve Unicode, quotes, newlines and
interpolation-like text, for example this JSON string value:

```json
{"text":"π🙂 `code` ${literal} \"quote\"\n"}
```

Use a nonreserved shell variable such as `clew_result_code`, never `status`.
Edit explicit text/IDs/handles; gaps stay unbound. Retired claim IDs need page-level
`remove`, changed evidence/source bindings need `replace`, beside `fragments`.
Preserve old packages and failed receipts. Nested/overlapping claims or external
edits outside this representation use the [manual selector route](reader-metadata.md#bind-already-authored-pages-by-location).

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/page_citations.py" compose --input ORIGINAL --output-dir NEW
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/reader_export_check.py" finalize --compose-root NEW --manifest READ/citations.json --renderer-command RENDERER_JSON --source-footers --output-dir FINAL
```

For updates add `--previous-index OLD_INDEX` to finalize. Repeat `--manifest` for
all old/new proof packages; retain explicit repository mappings (`--repositories`
when needed). Never merge/edit private proof objects. NEW and FINAL must be
absent with existing parents; FINAL must be outside compose/proof/previous-index
roots. Do not precreate stage directories.

Finalize checks the original/request against all authored pages, copies them,
runs existing bind, writes `sources.json` to the returned index, renders all
checked bound Markdown including citation link expansion, then runs full
export-check/native proof reconstruction. Inputs remain in place; unreconciled
Markdown changes fail. RENDERER_JSON is unchanged caller-trusted argv JSON with
separate `{input}`/`{output}` arguments, executed with caller permissions. The
renderer must be deterministic and independent of input/output locations.
For an ordinary request without a caller-selected theme or renderer, use the
[packaged Codeclew-shell Markdown renderer](../examples/markdown-renderer/README.md).
Copy the example to an owned tooling directory, explicitly install its pinned
dependency with the documented `npm ci` command, and save its trusted argv JSON
with separate `{input}`/`{output}` arguments and the requested `--lang`. Pass that
file as RENDERER_JSON to the existing checked finalize command above; do not invent
a new design/renderer or substitute historical native `docs render` for these pages.
The helper still does not select, install or sandbox a command automatically.
For a renderer update keep the previous copy and install the new one into a fresh
tooling directory. For required diagrams, set `--require-sequences` and supply
`--navigation FILE` in RENDERER_JSON. This checks rendered figures and matching
text steps on HTTP start and route pages. A malformed sequence JSON block may
render as a code preview, which does not satisfy this check.
For this packaged route, `--source-footers` materializes the per-page Sources
section after the same bind and records the effective renderer argv in FINAL.
Repeat `--source-view SAVED_VIEW` for already received supported views/unions;
their exact cited slices are reused without inspector queries. Without a saved
view, the existing bounded inspector supplies cited excerpts. No second bind,
manual source list or renderer patch is needed. Caller-selected renderers without
the `--sources` input keep their explicit workflow and omit `--source-footers`.

This example renders plain Markdown, including authored tables; it does not execute
additional document formats. A caller-selected trusted renderer remains supported.


For service-oriented reading (one or more services), that renderer accepts
optional explicit navigation JSON. Declare service ownership, local trigger kinds
and existing section links;
keep the shared-route origin separate from service-local starts and participant
roles. Titles, summaries and roles are short labels for already described bound
sections, not new facts or delivery/order guarantees inferred from topic names.
Retain navigation with the renderer and update it when pages or anchors change.
Its validation checks destinations; it adds no capture, planner or binding engine.

Require exit zero, `CHECKED_PAGES_FINALIZED` and `exportStatus: EXPORT_CHECKED`.
The result gives root, original/compose/authored/rendered/index/sources, manifests,
renderer, receipts, check and result paths; resolve relative paths under `root`.
Use it to report completion and continue required visual gates. Further help
discovery or duplicate unchanged native/export checks are unnecessary. Full
bind/render/export argv/stdout/stderr/exit receipts and check artifacts stay
local, including failures; inspect the reported stage/receipts on error. Normal
diagnostics and necessary repairs/rechecks remain available.

Completion is mechanical: semanticTruthAssessed stays false; full semantic/source
and visual review remain required. Nothing is published. For separate bind/render/
check operations use the manual route above. Bounds: 32 MiB original, 16,384
fragments, 64 pages, 2 MiB/page, 16 MiB total, 1–1,024 claims/page, 4,096 total.
Export is flat Markdown/HTML with an optional byte-checked `favicon.svg` referenced
by `<link rel="icon" type="image/svg+xml" href="favicon.svg">`. Other local assets,
nested/root-relative links, base URLs and srcset remain unsupported. Compose
itself checks no evidence.

## Update an existing checked export

Start from the previous finalization directory with `result.json`. For a prior
bounded run, use the checked output named by its report or the local promoted
package. A published `html/` alone lacks the original and citation bindings.
The old `result.json` gives the relative `original` and `checkedIndex` paths and
the retained `manifests`. Recover the original, full checked bundle and proof
packages from that run if any are missing.

Read the portions of the original that need changing. Use the [addressed edit
format](#addressed-original-edits) with the raw SHA-256 of the prior original.
Keep stable claim IDs and unchanged evidence, and preserve already agreed
editorial edits in the original.

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/page_citations.py" update-original --previous-final OLD_FINAL --edits EDITS_JSON --output-dir NEW_COMPOSE
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/reader_export_check.py" finalize --compose-root NEW_COMPOSE --previous-index OLD_INDEX --manifest OLD_MANIFEST --renderer-command RENDERER_JSON --output-dir NEW_FINAL
```

`NEW_COMPOSE/update.json` records the old index, original renderer request,
citation manifest paths and export options. Repeat `--manifest` for every
required old and new package. Reuse the admitted launcher/root and any existing
component tickets, repository mapping, and sequence, process search or source
footer options. Keep navigation for a text-only change. If scope changes, update
it with the affected pages and bind any genuinely new evidence explicitly.

On `PREVIOUS_ORIGINAL_OUT_OF_SYNC`, inspect the named pages and recover all agreed
edits in the original. For edits saved only to Markdown, reconcile them into the
corresponding original fragments with the same claim IDs and evidence, then
compose a fresh baseline and finalize it using the intact previous index and
manifests. Keep working copies of the edited files while reconciling. If the
previous bound package itself was changed, first recover its checked copy. Use
the newly checked baseline for any subsequent addressed update. Review the
changed reader answers against source before accepting the new checked output.

## Addressed original edits

Use `update-original` for addressed edits without rewriting old prose. Save
`originalSHA256` from compose/update; for an existing original compute its raw-file
SHA-256. Read needed fragments locally. All `start`/`delete` positions address the
same base page's zero-based `fragments` array:

```json
{"baseSHA256":"64_HEX_DIGITS","edits":[{"page":"guide.md","start":1,"delete":1,"fragments":[{"text":"Revised explanation.\n","id":"effect","evidence":["RETURNED_HANDLE"]}]}]}
```

`delete:0` inserts; empty `fragments` deletes an unbound heading/gap. Supply new
text and explicit IDs/evidence only. Existing IDs/handles must survive unchanged;
use direct original edits with explicit page metadata for removals/rebindings.
Untouched pages/fragments and remove/replace are retained. Stale versions,
duplicate/overlapping targets and invalid originals fail closed.

If `ORIGINAL_BINDINGS_CHANGED` reports new necessary evidence, keep both the new
text and its handles. The error identifies changed page/claim IDs and old/new
handles, and supplies explicit page `replace`/`remove` metadata. Patch the current
original directly, retaining all other pages/fragments; an affected page may be:

```json
{"page":"guide.md","replace":["effect"],"fragments":[{"id":"effect","text":"Expanded explanation.\n","evidence":["RETURNED_ORIGINAL_HANDLE","RETURNED_NEW_HANDLE"]}]}
```

Then run compose and finalize with `--previous-index PREVIOUS_CHECKED_INDEX` and
every required `--manifest`. `replace` names existing claim IDs whose evidence
changes; `remove` is only for intentionally retired claims. Do not remove a newly
required handle to satisfy a text-only update. Unknown/foreign handles still fail
binding validation. Text-only edits continue through `update-original` below.

```sh
python3 -I -S "$CODECLEW_SKILL_DIR/scripts/page_citations.py" update-original --input ORIGINAL --edits EDITS_JSON --output-dir NEW
```

The fresh atomic compose package includes local `edits.json`/`update.json`.
Stdout gives the new version/paths and at most 16 changed locations; the receipt
retains all. Preserve failures and reconcile external Markdown edits first: this
updates only the specified original. Continue full review and finalize above.
