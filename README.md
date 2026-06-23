# Paperless-ngx-RAG for Open WebUI
based on Paperless-ngx RAG by Julian Lugot patched by me

An [Open WebUI](https://github.com/open-webui/open-webui) **Filter function** that turns your
[Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) archive into a knowledge base for
any chat model. On every message it searches Paperless, pulls the **passages that match**, injects
them into the model's context, and asks the model to answer **only** from those documents — with
citation links back to the source.

This is a hardened fork of the original function by **Julian Lugod**, rewritten after a long
debugging session to fix retrieval relevance, query handling, grounding, and the classic
"needle-in-a-haystack" failure. The [Changelog](#changelog) documents what broke and why, so you
can avoid the same traps.

> **License:** MIT · **Type:** Open WebUI Filter (`inlet`) · **Backend:** Paperless-ngx REST API

---

## Table of Contents

1. [Features](#features)
2. [How it works](#how-it-works)
3. [Requirements](#requirements)
4. [Installation](#installation)
5. [Configuration (Valves)](#configuration-valves)
6. [Usage](#usage)
7. [Troubleshooting runbook](#troubleshooting-runbook)
8. [Changelog](#changelog)
9. [Design notes & lessons learned](#design-notes--lessons-learned)
10. [Known limitations](#known-limitations)
11. [Roadmap](#roadmap)
12. [Credits](#credits)
13. [License](#license)

---

## Features

- **Keyword retrieval against Paperless full-text** with an AND-first, OR-fallback strategy.
- **Passage extraction** — injects only the windows of text around each keyword match, not whole
  documents, so the answer-bearing lines aren't lost in a long file.
- **Strict grounding** — instructs the model to answer only from retrieved passages and to say so
  when nothing matches (anti-hallucination).
- **Citation links** — the model cites the exact Paperless preview URL; an explicit instruction
  blocks it from inventing links.
- **Visible citations** — retrieved passages are emitted to the UI so you can *see* what the model
  actually received.
- **Configurable** via Open WebUI Valves (URL, token, result count, excerpt window, toggles).

---

## How it works

The function runs as an Open WebUI **Filter** with an `inlet` hook, which fires **before** the
message reaches the model and may rewrite the message list. The pipeline per user message:

1. **Build the query.** The user's message is reduced to content words (CS/EN stopwords removed).
   _Why:_ Paperless full-text search is **AND by default** — a whole conversational sentence almost
   never matches any single document and returns zero results.
2. **Search Paperless.** Try the keywords joined with **AND** (precise). If that returns nothing
   and there is more than one keyword, retry with **OR** (recall). A single keyword needs no retry.
3. **Extract passages.** For each hit, take windows of `±EXCERPT_WINDOW` characters around **every**
   keyword occurrence, then merge overlapping windows. _Why:_ stuffing the full document triggers
   the model's "lost in the middle" failure; surfacing the matched passage removes the haystack.
4. **Inject context.** The passages plus grounding/citation instructions are prepended to the
   system prompt.
5. **Emit citations & status.** Passages are sent to the UI as citations, and a status line reports
   how many documents matched.

The model then generates the answer from the injected passages. **This function does retrieval and
grounding only — it does not replace your chat model.**

---

## Requirements

- **Open WebUI** with Functions/Filter support.
- **Paperless-ngx** reachable over HTTP, with an API token (My Profile → Tokens).
- **A capable chat model.** Retrieval is only half the job — the model still has to read the
  injected context and follow instructions. In testing, a small (≤8B) model failed to use the
  context (it drifted to writing code instead of reading the passage). A **14B-class model**
  (e.g. `qwen3:14b`) handled it reliably. Pick accordingly.
- **Network reachability from the Open WebUI container to Paperless.** Note that `localhost` inside
  the OWUI container is the container itself, not your host — see [Troubleshooting](#troubleshooting-runbook).

---

## Installation

1. In Open WebUI: **Admin Panel → Functions → ➕**.
2. Paste the contents of [`paperless_ngx_rag.py`](./paperless_ngx_rag.py) and save.
3. **Enable** the function.
4. Open its **Valves** (gear icon) and set at least `PAPERLESS_URL` and `PAPERLESS_TOKEN`.
5. **Enable the function for the model/chat** you want it to augment.

---

## Configuration (Valves)

| Valve | Default | Description |
|---|---|---|
| `PAPERLESS_URL` | `""` | Paperless base URL, **no trailing slash** (e.g. `http://192.168.1.10:8000`). Must be reachable from the OWUI container. |
| `PAPERLESS_TOKEN` | `""` | API token from Paperless (My Profile → Tokens). |
| `TOP_K` | `5` | Max documents retrieved. Keep low (3–5); large values bloat context for little gain. |
| `EXCERPT_WINDOW` | `450` | Characters of context on each side of every keyword match. Raise (600–700) if passages get cut off mid-record. |
| `INJECT_FULL_CONTENT` | `false` | Also dump each document's full text. **Leave OFF** — it reintroduces the needle-in-haystack problem. |
| `SHOW_CITATIONS` | `true` | Emit retrieved passages as visible citations in the UI. |
| `ENABLE_CITATION_LINKS` | `true` | Instruct the model to cite the source preview link. |
| `STRICT_GROUNDING` | `true` | Answer only from retrieved passages; say so when nothing matches. |

> **URL/port gotcha:** the published host port (e.g. `:10000`) only exists on the host. Inside a
> shared Docker network, Paperless usually listens on its **internal** port (`:8000`). Use either
> `http://<host-ip>:<published-port>` **or** `http://<paperless-container>:8000` — don't mix them.

---

## Usage

Just ask questions in chat. The filter searches Paperless, injects matched passages, shows a
status line (`🔍 Searching… → ✅ Found N documents`), and renders the source passages as citations.
The model answers from the documents and links back to them.

If nothing matches, with `STRICT_GROUNDING` on the model is told to say so rather than invent an
answer.

---

## Troubleshooting runbook

These steps isolate failures fast. They are ordered from "rule out the backend" to "it's the model."

### 1. Does Paperless itself find the document?

Run from anywhere that can reach Paperless. Replace `<PAPERLESS_URL>` and `<TOKEN>`:

```bash
curl -s -G "<PAPERLESS_URL>/api/documents/" \
  -H "Authorization: Token <TOKEN>" \
  --data-urlencode "query=<keyword>" \
  --data-urlencode "page_size=10" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print('count:', d['count']); [print(x['id'], round(x.get('__search_hit__',{}).get('score',0),3), x['title']) for x in d.get('results',[])]"
```

- **Returns the doc** → the backend is fine; the problem is the function or the model.
- **Empty content / gibberish** → an OCR problem; set `PAPERLESS_OCR_LANGUAGE` and re-run OCR.
- **`count: 0` for a whole sentence but `count: 1` for a single keyword** → expected. Paperless
  full-text is **AND**; a conversational sentence matches nothing. This is exactly what the
  keyword-reduction logic in the function handles.

> Use `--data-urlencode` + `-G` whenever the query contains spaces or non-ASCII characters,
> otherwise the URL breaks.

### 2. Can the Open WebUI container reach Paperless?

The function runs **inside** the OWUI container, which has its own network view:

```bash
docker exec -it open-webui curl -s -H "Authorization: Token <TOKEN>" \
  "<PAPERLESS_URL>/api/documents/?query=<keyword>&page_size=5"
```

- **Connection refused / timeout** → networking. The most common cause is a `localhost` /
  `127.0.0.1` URL in the valves: that's the OWUI container, not your host. Use the host IP +
  published port, or the Paperless container name + internal port.

### 3. Is the auth header right?

Paperless expects `Authorization: Token <key>`. Some community functions send `Bearer <key>`,
which Paperless rejects (401/403) and the function swallows as "No matching documents." This fork
uses `Token`.

### 4. Watch the logs during a query

```bash
docker logs -f paperless        # backend: see the incoming /api/documents request + status code
docker logs -f open-webui       # the function's print() output / tracebacks
```

A 200 on `/api/documents/?query=…` means the call is correct; 401/403 is auth; nothing arriving
means the function isn't calling Paperless at all (wrong URL, disabled, or erroring earlier).

### 5. Is it the model?

If retrieval is confirmed working (you see the right passage in the citations) but the answer is
wrong or invented, **it's the model**, not the function:

- The model ignores the context, hallucinates, or writes code instead of reading → **use a bigger /
  more instruction-following model.**
- Counterintuitive but real: raising `TOP_K` with full-document stuffing makes accuracy **worse**
  (more haystack). This fork avoids it by injecting passages only.

### 6. Empty results even though the document exists

If the document is in a different language than the query (e.g. an English CV vs a Czech question),
keyword search **cannot bridge it** — `kryptografie` will never match `cryptographic`. This is the
ceiling of keyword search; see [Roadmap](#roadmap) for the semantic-search fix.

---

## Changelog

### v1.0 — original (Julian Lugod)
- Sent the **entire user message** as the Paperless query.
- Ordered results by **date** (`ordering=-created`).
- N+1 fetch: a list call followed by a detail call per document.
- Grounding instruction present but **commented out**.

### Patched fork → **v1.5**
Consolidated set of fixes (intermediate versions 1.1–1.4 explored the query strategy and context
handling; the net result is below):

- **Query is reduced to keywords**, then searched **AND-first with an OR fallback**.
  _Fixes:_ conversational sentences returning zero results under Paperless's AND semantics.
  _(An early iteration OR-joined keywords unconditionally — this **diluted relevance** and was
  reverted. Don't do it.)_
- **Removed `ordering=-created`.** _Fixes:_ date sorting overrode full-text relevance ranking, so
  the most relevant document was not necessarily returned.
- **Passage extraction instead of full-document stuffing** (windows around every keyword match,
  merged). Full-content dump moved behind `INJECT_FULL_CONTENT`, **off by default**.
  _Fixes:_ the model missing a single relevant line buried in a long document ("lost in the middle").
- **Strict grounding instruction uncommented** and a fallback message injected when nothing matches.
  _Fixes:_ the model inventing facts when retrieval was empty.
- **"Do not invent links" instruction** added. _Fixes:_ the model fabricating citation URLs.
- **Visible citations** emitted to the UI. _Adds:_ the ability to see what was actually retrieved.
- **Content taken from the list endpoint** when present (fewer HTTP calls / failure points).
- **`Accept` header normalized** to what the API reliably accepts.

---

## Design notes & lessons learned

- **Paperless full-text is AND by default.** A whole sentence matches nothing; reduce to keywords.
- **Don't OR-join keywords blindly.** OR broadens the match and dilutes relevance — a common
  keyword can outrank the document you actually want.
- **Don't sort by date.** It silently overrides relevance ranking.
- **Don't stuff whole documents.** Inject the matched passage. Under full-document stuffing, raising
  the document count made answers *worse*, not better.
- **Model capability is part of the system.** Retrieval can be perfect and the answer still wrong if
  the model is too small to use long context or follow instructions. Test the end-to-end chain, not
  just the search call.
- **Verify from inside the container.** A curl that works on the host says nothing about what the
  OWUI container can reach.

---

## Known limitations

- **Keyword search only.** Matching depends on shared words. Synonyms and paraphrases
  (`payment security` vs the literal text) won't match unless the term is present.
- **No cross-language retrieval.** A query in one language won't find a document written in another
  (e.g. a Czech question against an English document). This is the single biggest limitation.
- **No embeddings / re-ranking.** Relevance is whatever Paperless full-text returns.
- **Depends on OCR quality.** If a document's OCR text is empty or garbled, it can't be retrieved.

---

## Roadmap

- **Semantic search via embeddings.** Add a (multilingual) embedding model so retrieval matches by
  *meaning* rather than exact words — this bridges both the synonym and the cross-language gaps.
  Multilingual sentence-embedding models are a good fit for mixed-language archives.
- **Consider native Paperless-ngx AI Document Search.** Recent Paperless-ngx releases include
  built-in semantic ("similar documents") search. If you're on a current version, that may be a
  cleaner path than this filter for semantic retrieval — this function remains useful as a
  lightweight, model-agnostic keyword RAG layer.

---

## Credits

- Original function: **Julian Lugod** (MIT).
- Hardening, query/grounding/passage fixes, and this documentation: produced during a hands-on
  debugging session.

---

## License

MIT. See the header in [`paperless_ngx_rag.py`](./paperless_ngx_rag.py).
