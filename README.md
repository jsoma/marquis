# marquis

Light-glue journalism workbench built on `laceleaf`, `laceleaf.ui` (`laceleaf-ui.css` + `<laceleaf-*>` components), `starlette` + `uvicorn`, `pydantic-ai` + `pydantic-ai-harness`, `litellm`, and `lit-html`.

## Architecture
- **`src/marquis/store.py`**: Two-table SQLite `shell.db` (`turns` and single-row `agent_state` checkpoint) plus thread-safe in-memory async `EventBus` for SSE.
- **`src/marquis/bucket_ops.py`**: Shared JSON encoding, table `role` classification (`system`/`layer`/`table`), reserved table-name allocation, unbounded temp-staged multipart uploads, SQL, search, and workspace inspection.
- **`src/marquis/jobs.py` & `src/marquis/_action_runner.py`**: Project-owned cancellable subprocess jobs (`<project>/actions/*.py`) with isolated JSON protocol stdout, live progress streaming, and process-group `SIGTERM` -> `SIGKILL` stop.
- **`src/marquis/actions/`**: Shared `helpers.py` and 6 seeded starter actions (`read_text.py`, `read_pages.py`, `transcribe.py`, `extract.py`, `find.py`, `geocode.py`). Upload only stores files; when a drop includes PDFs or images, the server starts `read_text` as a job (text layer only, no OCR). `read_pages` is the opt-in Re-read (OCR) button. A project without `read_text` keeps the files and shows them as "Text not read yet".
- **`src/marquis/server.py`**: Thin Starlette + Uvicorn ASGI app mounting `laceleaf.ui.asgi_app(bucket, prefix="")` at `/laceleaf`, serving self-describing `views/*.js` modules, `/api/events` SSE stream, `/api/actions/*`, `/api/jobs/*`, `/api/tables/*`, `/api/ask`, and `/api/turns/*`.
- **`src/marquis/agent.py`**: Native async `pydantic-ai` loop with `ClearToolResults(max_tokens=16_000, keep_turns=1)`, serialized per-conversation turns, and workspace/view/action tools.
- **`src/marquis/shell/assets/` & `src/marquis/views/assets/`**: Single-document shell and starter views composed directly from `<laceleaf-*>` elements.

## Run
```bash
python -m marquis.cli \
  --project ./marquis-project \
  --host 127.0.0.1 --port 8765 \
  --model google:gemini-3.5-flash-lite \
  --extract-model gemini/gemini-3.5-flash-lite \
  --ocr-model gemini/gemini-3.5-flash-lite
```


## Project actions

Use `GET /api/actions` to list actions and `GET /api/actions/{name}` to inspect a form. The agent sees the same fields through `describe_action(name)`. Add literal `TITLE` and `PARAMS` assignments to a project action to publish its form. Validation belongs in `run(bucket, params)`.

Find uses the configured extraction model. Geocode sends distinct normalized addresses to the selected provider. For sensitive addresses use a trusted Photon or Nominatim server. Saved keys live in `~/.config/marquis/secrets.env` (override with `MARQUIS_SECRETS_FILE`). Only run trusted projects since action subprocesses can access those credentials.

Both actions write to new tables. Leave `output_table` blank for a unique name. Geocode reuses committed matches and misses for the same provider, endpoint and options. Temporary failures have `geocode_status=error` and are retried on the next run. Geocodio and Mapbox use native batches. Mapbox requires permanent storage. Laceleaf checkpoints progress during a run. Stopping may repeat uncommitted lookups.

Geocode writes the new coordinates to `lat` and `lon`, the lookup status to `geocode_status`, and the input row reference to `source_ref`. Existing columns with those names gain an `original_` prefix, repeated as needed to preserve every value.
