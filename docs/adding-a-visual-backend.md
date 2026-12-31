# Adding an optional L3 visual backend

Third-party image / video backends are opt-in: Kling stays the default, and a backend is
used only when `VISUAL_IMAGE_PROVIDER` or `VISUAL_VIDEO_PROVIDER` names it.

## Files a backend PR should touch

| File | What |
| --- | --- |
| `layers/L3_visual/providers/<name>.py` | The backend itself (new file) |
| `tests/test_<name>_provider.py` | Its tests (new file) |
| `config/settings.py`, `.env.example` | Its settings, all empty / off by default |
| `layers/L3_visual/providers/registry.py` | Video backends only: one `register(...)` call |
| `README.md`, `README.zh-CN.md` | One row in the environment variable table |

`layers/L3_visual/text_to_image.py` is **not** edited.

## Image backends: declare, don't dispatch

At the bottom of your module:

```python
from layers.L3_visual.providers.image_backends import ImageBackend

IMAGE_BACKEND = ImageBackend(
    name="mybackend",                      # VISUAL_IMAGE_PROVIDER=mybackend
    module=__name__,
    model_setting="mybackend_image_model", # default model when the caller passes none
    aliases=("my_backend",),
)
```

`text_to_image(prompt, output_path, *, negative_prompt, aspect_ratio, model,
character_ref_path, positive_suffix)` in the same module is called and returns an
`ImageResult`. Arguments your API does not support are logged and ignored.

## Downloading results: always `safe_download`

Result links come from the provider's response, so they are untrusted. Never fetch them
with `client.get` yourself:

```python
from layers.L3_visual.providers.safe_download import safe_download

await safe_download(
    url,
    output_path,
    kind="video",            # or "image": checks the MP4 / image header
    client=client,           # optional, reuse your httpx.AsyncClient
    auth_headers=lambda u: _auth_headers() if _is_api_url(u) else None,
)
```

It enforces https, public addresses only (a local fake-IP proxy is tolerated), a re-check
on every redirect, the API key only where `auth_headers` allows, a size limit, refusal of
HTML/JSON error pages, and a `.part` file renamed only on success.

Inline results (`b64_json`) need no download: decode with `base64.b64decode(..., validate=True)`.

## Video backends

* Register in `registry.py` with honest `ProviderCapabilities` (durations, ratios,
  `price_verified=False` unless the price is published).
* Unsupported parameters raise `ProviderSpecError` instead of being silently changed
  (`strict_spec=True`).
* Save the task id before polling; on a poll or download failure raise
  `ProviderPendingError(message, task_id)`. Hold the quote unless the supplier already reported a charge. The
  next attempt at the shot collects that task, from whichever model took it, instead of paying again.
  Add the backend to `RESUMABLE_PROVIDERS`, so that a restart in the middle of a fallback does the same.
  `paid_task` in `task_receipt.py` does this and the next point for a backend that submits once and polls
  (see `atlascloud.py`).
* When the provider itself reports the task as failed, call `archive_failed` and raise
  `ProviderTaskFailedError(message, task_id)`. The task may still be charged: its receipt
  stays beside the clip as `<receipt>.<task id>.failed`. Use the reported charge when known.
  Another video is bought only after a passing fault and within the budget that is left.
  Build the message with `failure_text`, which keeps the error code: a refusal of the content
  is never a passing fault, even when the provider adds "please try again later".
* When the provider does not report the actual cost, leave `cost_is_estimate=True`;
  the registry then fills in your per-second estimate. Only an explicit zero on a complete bill
  counts as a free task.

### Kling video receipts

The [current API](https://klingai.com/document-api/api/video/4-0-flash/video-omni/query-omni-video-single)
returns one or more deductions in `billing`. Sum the `amount` values after conversion.
The [legacy API](https://klingai.com/document-api/api/video/2-5-turbo/image-to-video/query-image-to-video-single/legacy)
reports credits in `final_unit_deduction` and discounted cash in `final_balance_deduction.quota`.
When currency is absent on the legacy endpoint, the adapter assumes CNY in Beijing and USD in Singapore.
USD uses `USD_CNY_RATE`. For a video resource pack, set `KLING_VIDEO_UNIT_CNY` to the effective CNY
cost per credit only if you know it. Otherwise a positive credit deduction keeps the estimate.
An incomplete or unconvertible bill leaves `actual_cost_cny` null. Retakes with uncertain charges
or invoices above the accepted price remain available for administrator review.

If a receipt cannot be read or a write left a temporary file, reconcile the original task ID
with the provider before retrying. Keep the receipt and the temporary file for diagnosis.

## Tests

* Mock every HTTP call; no real network and no real key.
* The test suite answers DNS for `safe_download` (see `tests/conftest.py`); use the
  `fake_download_dns` fixture to test private or fake-IP addresses.
* Hand-written fake clients can serve `safe_download`'s streaming with
  `tests.http_fakes.add_stream_support`, and `mp4_bytes()` / `png_bytes()` give bodies
  that pass the content checks.
