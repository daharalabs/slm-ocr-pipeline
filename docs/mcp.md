# The MCP tool

An agent that speaks the [Model Context Protocol](https://modelcontextprotocol.io) can parse a file from the developer's machine with one tool, `parse_document`. It runs as a local server over **stdio**, sends a file from a workspace folder to a **target**, and answers with the **document**'s Markdown. It is in [`clients/mcp/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/clients/mcp/) (`slm_ocr_mcp`) and was built in [milestone 12](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-12-gateway.md). Terms in **bold** are defined in [`GLOSSARY.md`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md). Here the workspace is the one folder on the developer's machine that the tool reads from.

The server opens no port: it has no HTTP or SSE transport. It holds the credential of one target, and reads nothing outside its workspace.

## What the tool does

`parse_document(file_path, include_elements=false)` checks the file, submits it, reads the **job** until it has finished, then reads its result, as the [contract](contract.md) describes.

| The job | The answer |
| --- | --- |
| `succeeded` | A summary (the job ID, the status, and the number of **pages** and of **elements**), then the Markdown. With `include_elements`, then the elements as JSON. |
| `partial` | The same, with the page and ID of each element that failed. It is not an error. |
| `failed` | An error result with the job's reason. |

A refused file, a document the target refuses and a refusal by the target's perimeter are error results too, each saying why.

## Installing it

It needs [uv](https://docs.astral.sh/uv/) and a checkout of the [repository](https://github.com/daharalabs/slm-ocr-pipeline). No package is published. Either run it from the checkout:

```sh
uv run --directory /path/to/slm-ocr-pipeline --package slm-ocr-mcp slm-ocr-mcp
```

or install it on its own, without the pipeline and its models, and run `slm-ocr-mcp`:

```sh
uv tool install /path/to/slm-ocr-pipeline/clients/mcp
```

## Configuring it

The server reads its settings from its environment, and stops at start, with a message that names the variable, when one is missing or wrong.

| Variable | What it is |
| --- | --- |
| `SLM_OCR_MCP_WORKSPACE` | Required. The folder documents are read from, as an absolute path. A relative one is refused: there is no default. |
| `SLM_OCR_MCP_URL` | Required. The target's base URL. `http://` is accepted only for this machine (`localhost`, `127.0.0.1`, `[::1]`). It holds no user name, password, query or fragment. |
| `SLM_OCR_MCP_AUTH` | Required. `gateway`, `modal` or `none`, which is only for a URL on this machine. |
| `SLM_OCR_MCP_API_KEY` or `SLM_OCR_MCP_API_KEY_FILE` | The key of the `gateway` mode, sent as `Authorization: Bearer`. |
| `SLM_OCR_MCP_MODAL_KEY` or `SLM_OCR_MCP_MODAL_KEY_FILE` | The token ID of the `modal` mode, sent as `Modal-Key`. |
| `SLM_OCR_MCP_MODAL_SECRET` or `SLM_OCR_MCP_MODAL_SECRET_FILE` | The token secret of the `modal` mode, sent as `Modal-Secret`. |
| `SLM_OCR_MCP_CA_FILE` | The certificate of a private certificate authority, in PEM. When it is set, only that authority is trusted. |
| `SLM_OCR_MCP_TIMEOUT` | The deadline of one call, in seconds. 900 by default. |
| `SLM_OCR_MCP_MAX_CHARS` | The most characters of Markdown and elements in one answer. 100000 by default. |

Each server has one target. An agent that uses two is given two entries.

An entry for an agent that reads an `mcpServers` map, for the Kubernetes target:

```json
{
  "mcpServers": {
    "slm-ocr": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/slm-ocr-pipeline", "--package", "slm-ocr-mcp", "slm-ocr-mcp"],
      "env": {
        "SLM_OCR_MCP_WORKSPACE": "/path/to/documents",
        "SLM_OCR_MCP_URL": "https://ocr.example.com",
        "SLM_OCR_MCP_AUTH": "gateway",
        "SLM_OCR_MCP_API_KEY_FILE": "/path/to/api-key"
      }
    }
  }
}
```

The gateway that asks for this key, and the keys themselves, are tasks of milestone 12 that are not built yet.

For the Modal target, whose proxy takes a token of two parts:

```json
{
  "mcpServers": {
    "slm-ocr-modal": {
      "command": "slm-ocr-mcp",
      "env": {
        "SLM_OCR_MCP_WORKSPACE": "/path/to/documents",
        "SLM_OCR_MCP_URL": "https://your-workspace--your-app.modal.run",
        "SLM_OCR_MCP_AUTH": "modal",
        "SLM_OCR_MCP_MODAL_KEY_FILE": "/path/to/token-id",
        "SLM_OCR_MCP_MODAL_SECRET_FILE": "/path/to/token-secret"
      }
    }
  }
}
```

The Modal target itself is milestone 6, which is not built yet.

To try the tool now, with no engine and no model, run the in-memory implementation of the contract with `just serve-memory`, and set `SLM_OCR_MCP_URL` to `http://127.0.0.1:18010` and `SLM_OCR_MCP_AUTH` to `none`. Its results are the contract's examples, whatever the document holds.

Keep a key file and the configuration outside the workspace: an agent that can read the workspace can read what is in it.

## The workspace

- `file_path` is relative to the workspace. An absolute path, an empty one, and on Windows a drive, a share or an alternate data stream (`:`) are refused.
- The path is resolved, following symbolic links, and refused unless the result is inside the workspace. So `..` and a link that stay inside are allowed, and those that lead outside are refused. A refusal names the path as it was given and nothing outside the workspace.
- The open cannot be raced out of the workspace. On Linux and macOS the file is opened from the workspace's own directory, one component at a time, following no link. On Windows the opened file is refused unless its final path is inside the workspace.
- Only a regular file is read: a directory, a FIFO and a device are refused.
- A file with **more than one hard link is refused**, even when its other names are inside the workspace: one of them could be outside, and they cannot be found cheaply. Copy the file into the workspace.

## Limits

| Limit | Value |
| --- | --- |
| Size of a file | At most 10 MiB (10,485,760 bytes), the contract's limit, checked before anything is sent. |
| Type | A PDF, a PNG or a JPEG, judged by the file's first bytes and never by its name. |
| Pages and pixels | The target's to judge; its refusal is passed on. |
| Length of an answer | `SLM_OCR_MCP_MAX_CHARS` characters of Markdown, failed elements and elements together. Markdown is taken first, and elements are cut at whole elements. The summary says what was cut and how long it all is. |

## Waiting, retries and repeated calls

A target that scales to zero takes minutes to start, so a call waits up to its deadline, 900 seconds by default. It reads the job after one second, then at pauses that grow by half each time to at most ten seconds, and sends a progress notification with the job's status each time, when the agent asked for progress. An agent with a time limit of its own on a tool call has to allow at least the deadline, or reset its limit on progress.

Each request has its own time limits: 10 s to connect and for a connection from the pool, 30 s between bytes written, and, to read the answer, 75 s for a submission and 30 s for a read.

A read of a job or of its result is repeated, with back-off, when the connection fails or times out, or the answer is 429, 502, 503 or 504.

A **submission is sent again only when it certainly made no job**: when no connection could be made, on a 429 from the perimeter, and on a 503 with the code `service_unavailable`, which a target answers before it writes anything. After a 429 the tool waits the time the answer asks for. Any other failure, such as a lost or late answer, a 500, or a 503 without that code, leaves the outcome unknown: a job may exist, which on Modal is paid for, so the tool does not send the document again and says so. Calling it again submits it anew.

When the deadline passes, the answer is an error that gives the job ID. The job runs on. **Calling `parse_document` again with the same file continues that job** without submitting it again: the server keeps, while it runs, the job of each unfinished call by the file's content (its SHA-256). Restarting the server forgets them. A job that finished, failed or expired is forgotten, so a later call submits the file anew. A cancelled call stops reading the job; the contract has no way to cancel the job itself.

## Credentials

A credential is sent only to the target in `SLM_OCR_MCP_URL`: over `https`, or over `http` to this machine, for which no proxy of the environment is used. Redirects are not followed. It is kept out of every answer, progress message and log line, even when a target or a document repeats it. The server writes its logs to standard error, and nothing but the protocol to standard output.

## How it is tested

The tool's tests run in CI on Linux, macOS and Windows (the job `mcp`, or `just test-mcp`). An MCP client from the official SDK starts `slm-ocr-mcp` over stdio and calls the tool against the in-memory implementation and against a stand-in for each target's perimeter. That client is driven by a test, not by a model.
