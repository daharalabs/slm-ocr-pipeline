# Contracts

The files both **targets** are held to. They are language-neutral, and none is generated from an implementation: the interface and the schema are written by hand.

- [`openapi.yaml`](openapi.yaml): the HTTP interface, as an OpenAPI 3.1 document. See [the HTTP contract](#the-http-contract).
- [`result.v1.schema.json`](result.v1.schema.json): the result of one **job**, as JSON Schema draft 2020-12.
- [`examples/valid/`](examples/valid/): results that satisfy version 1.
- [`examples/invalid/`](examples/invalid/): results that each break one rule. [`core/tests/test_result.py`](../core/tests/test_result.py) names the rule each one breaks.
- [`examples/http/`](examples/http/): the other bodies of the HTTP interface, one for each job state and each error code in use. `openapi.yaml` points at each as an example of the response it illustrates, and [`core/tests/test_openapi.py`](../core/tests/test_openapi.py) checks it against that response's schema.
- [`examples/documents/`](examples/documents/): small **documents** that the contract suite submits, some to be accepted and some to be refused, written by [`contract-suite/scripts/make_documents.py`](../contract-suite/scripts/make_documents.py).

`valid/` and `invalid/` hold results only.

Python code reads and writes a result with the types in [`slm_ocr.result`](../core/src/slm_ocr/result.py). Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

## The HTTP contract

[`openapi.yaml`](openapi.yaml) describes submitting a **document**, reading its job and reading its result: the job states and the transitions between them, the limits on a document, and every status and error code each operation can return. The result it returns is `result.v1.schema.json`, referenced by relative path, so a validator has to resolve that reference against this directory. The contract has no authentication, which is the job of each target's perimeter. A request for a path or a method this document does not describe is outside the contract, and so is its answer.

The document is written by hand and implementations are tested against it ([ADR 0006](../docs/adr/0006-contracts-are-written-first.md)). Its `info.version` is the version of the HTTP interface, which has [its own versioning policy](#the-http-interface).

- **One document.** A submission has exactly one part named `document`. More than one is 400 `multiple_documents`.
- **Part headers.** A target may answer 400 `missing_document` to a request with a part header that HTTP does not allow, such as one holding a control character (U+0000 to U+001F, other than the tab, or U+007F), which [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#section-5.6.4) does not let a sender put there, or with a part whose headers are more or longer than it accepts. It need not: the in-memory implementation accepts a control character. A sender can percent-encode such a character in a file name ([RFC 7578](https://www.rfc-editor.org/rfc/rfc7578#section-2), section 2).
- **Signature.** The type is judged by the first bytes of the document, at offset 0: `%PDF-`, the 8-byte PNG signature, or `FF D8 FF`. A PDF has no wider window.
- **Encrypted PDFs.** A PDF that needs a password to open is 422 `unreadable_document`. One encrypted with only an owner password, which restricts printing or copying, is accepted like any other PDF.
- **Pixels.** An image of more than 89,478,485 pixels, its width times its height, is 422 `unreadable_document`, however small it is as a file. A target may also answer it for an image within that limit that has a side too long to decode: a PNG more than 33,554,424 pixels wide, or a JPEG more than 65,500 pixels wide or high.
- **Pages.** A target may have a page limit, and then refuses a PDF with more pages as 422 `too_many_pages`. The value of the limit is the target's configuration; the contract does not fix it. Both this limit and the one on pixels are judged after the signature, where the check that the document can be opened stands in the order.
- **Location.** It is a URI reference resolved against the request's URL, so a target served under a path prefix includes the prefix in it, or sends a relative reference.
- **Size.** The 10 MiB limit is on the document. A target accepts a request body of at least 10 MiB + 64 KiB (10,551,296 bytes); above that it may answer 413 `document_too_large` before reading the fields.
- **Timestamps** are RFC 3339 date-times in UTC, ending in `Z`. In JSON Schema `format` is only an annotation unless the validator is told to check it, so a validator must enable format checking for `date-time`, as the contract suite does. In JSON Schema the `$` of a pattern means the very end of the string; a validator whose `$` also matches before a final newline, as Python's does, has to anchor it.

The contract suite, in [`contract-suite/`](../contract-suite/), checks a running target over HTTP: `just contract <base-url>`. It covers submitting a document and reading its job; [running the contract suite](../docs/contract.md) says how.

## The result

A result holds `schema_version`, the **document**'s `pages` (each with its `number`, counted from 1, its `width` and `height`, and their `unit`: `point`, 1/72 inch, for a PDF, or `pixel` for an image), the whole document's `markdown`, and its `elements`. `pages` holds every page of the document, numbered 1 to n, in order.

A page's `width` and `height`, and every bounding box on it, refer to the page as displayed, after PDF rotation and image orientation are applied.

Each **element** has:

- `id`, unique within the result;
- `type`, one of the [element types](#element-types);
- `layout_label`, optional: the layout model's own label for the **region**, when layout detection ran;
- `page`, the number of its page;
- `bounding_box`, `[x0, y0, x1, y1]` as fractions of the page, origin top left, so that a box does not depend on the resolution a page was rasterised at. An element from a **single-stage** recogniser that gives no box carries the whole page, `[0, 0, 1, 1]`;
- `reading_order`, its position in the reading order of the whole document, lower first. Positions are unique but need not be consecutive;
- `status`, `succeeded` or `failed`.

A succeeded element has `text`, which is empty when there is nothing to read, as in a figure with no lettering. A table also has `text_format`, `html` or `markdown`, and a formula has `text_format` `latex`. An `other` element may have a `text_format`, as when a single-stage recogniser returns a whole page as Markdown. No other type has one.

A formula's `text` is LaTeX without math delimiters: no `$$…$$`, `\[…\]` or `$…$`. The `text` of an element without a `text_format` is plain text with no markup: no heading markers, list markers or emphasis. Markup lives in the document-level `markdown`, in tables, in formulas, and in `other` elements that declare a `text_format`.

A succeeded element has `confidence`, in [0, 1], only when the **recogniser** provides it; an absent confidence means unknown, not low.

A failed element has an `error` with a `message`, and no `text`, `text_format` or `confidence`, so a failure cannot pass for empty content.

A field that does not apply is absent. The schema accepts no nulls.

Some rules are beyond JSON Schema. The semantic check, which the Python types run when they parse a result, requires that pages are numbered 1 to n in order, that element IDs and reading-order positions are unique, that every element is on a page of the document, and that `x0 < x1` and `y0 < y1`.

## Versioning

`schema_version` is a semantic version, `MAJOR.MINOR.PATCH`. Each major version has its own file, `result.v<MAJOR>.schema.json`. Producers write the schema file's version as `MAJOR.MINOR.0`, and consumers accept any patch.

- A patch changes only descriptions and documentation, never what a result may hold.
- A **new element type** or a **new optional field** is a minor version. It is made in the same file, and the new version is added to the `schema_version` list there, so earlier results stay valid.
- **Any other change to what a result may hold** is a new major version in a new file: removing or renaming something, requiring what was optional, changing what a value means, or adding a value to another closed list (`status`, `unit`, `text_format`). Old files stay.

**Producers are strict.** The schema of a version closes the list of element types with an `enum` and sets `additionalProperties: false` on every object, so a producer cannot send what its version does not define.

**Consumers are lenient.** A consumer reads an element type it does not know as `other` and ignores a field it does not know, so that a newer minor version does not break it. The Python types do both, for any version 1. The schema file is the producer's rule: validating a newer result against an older copy of it rejects the new parts.

### The HTTP interface

The `info.version` of [`openapi.yaml`](openapi.yaml) is a semantic version too, and its major version is the `/v1` path prefix.

- **Additive**, raising the minor version: a new optional response member, a new optional request field or header, a new operation, and a new error `code`. A client treats a `code` it does not know by its HTTP status, and ignores a member it does not know.
- **Breaking**, needing a new `/vN` prefix: removing or renaming anything, a new job `status`, or a new major version of the result (`result.v2`).
- A new minor version of `result.v1` raises the minor `info.version`.
- **A new limit** on documents or on the number and length of a part's headers, or **a new permission to refuse a request that is not well formed**, raises the minor `info.version`, as 1.1.0 did with its limits on pixels and pages, and 1.2.0 with part headers that HTTP does not allow or that pass the target's limits on them.

## Element types

The list is kept small: a type earns its place when a consumer would treat the content differently, whether to build an outline, to render markup, or to set page furniture aside before indexing. Everything else is `other`, and `layout_label` keeps the finer label where there is one.

| Type | What it holds |
| --- | --- |
| `title` | The title of the document. |
| `section_heading` | The heading of a section or subsection. |
| `paragraph` | Running text. |
| `list_item` | One item of a bulleted or numbered list. |
| `table` | A table, as HTML or Markdown. |
| `formula` | A displayed formula, as LaTeX. |
| `figure` | A picture, chart or diagram; its text is whatever can be read in it. |
| `caption` | The caption of a table or figure. |
| `page_header` | A running header at the top of a page. |
| `page_footer` | A running footer at the bottom of a page. |
| `page_number` | A printed page number. |
| `footnote` | A footnote. |
| `code` | Source code or other preformatted text, where line breaks and spaces matter. |
| `other` | Anything else, and a whole page read by a single-stage recogniser that does not say what it found. It may say its `text_format`. |
