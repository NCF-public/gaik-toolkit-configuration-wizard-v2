# Upload content check

After the malware check ([SCANNER.md](SCANNER.md)), the api can ask Azure AI
Content Safety whether an uploaded image or document is allowed under the terms
of use (`services/content_safety.py`). The service grades four categories (hate,
sexual content, violence, self-harm) 0, 2, 4 or 6. A file graded at or above the
block level in any of them is refused with `422 input_unsafe` and never written,
so it does not reach the agent, the sandbox run or a model. The refusal names no
category; the api log has the category and severity, never the file's name or
content.

## What is checked

| Upload | How |
|---|---|
| PNG, JPEG, GIF, WebP, BMP, TIFF | Image analysis of every frame (an animation, a multi-page TIFF), at most 20 frames. Each frame is sent as a copy within the service's limits (50 to 2,048 pixels a side, at most 4 MB), shrunk or padded, never stretched; the stored file is the original. An image over 64 million pixels or 20 frames is refused as not checkable. |
| PDF, DOCX, XLSX, TXT, MD, CSV, JSON | Text analysis of the file's text (every XML part of an office file, UTF-8, UTF-16 or cp1252 text), in pieces of at most 10,000 characters. Tokens with no letter (numbers, dates, prices) are left out. More than `WIZARD_CONTENT_SAFETY_MAX_CHARS` (default 1,000,000) is refused as too large to check fully. A document whose text cannot be read (damaged, a part over 20 MB unpacked) is refused as not checkable; a document read with no text passes, so a scanned PDF passes with its pages unchecked. |
| WAV, MP3, M4A | Not checked: the service takes no audio. |

Images inside a PDF or an office file are not checked here. Those, and audio,
still meet the model provider's own content filter when they reach a model.

## Settings

| Variable | Value |
|---|---|
| `WIZARD_CONTENT_SAFETY_ENDPOINT` | The Content Safety resource, `https://<name>.cognitiveservices.azure.com`. |
| `WIZARD_CONTENT_SAFETY_KEY` | Its key, from a Secret. |
| `WIZARD_CONTENT_SAFETY` | `required` or `off`. Unset: `required` when an endpoint is set, `off` otherwise. |
| `WIZARD_CONTENT_SAFETY_BLOCK_AT` | The lowest severity refused: `2`, `4` (default, medium and high) or `6`. |
| `WIZARD_CONTENT_SAFETY_MAX_CHARS` | The most text checked in one file, at least 10,000 (default 1,000,000). |

## Fails closed

With the check required, an upload is refused with `503 scanner_unavailable`
and nothing is stored when the service does not answer (20 s for each read of
the connection, 50 s for a whole request once it is sent) or answers without
grading all four categories. At most four requests run at a time in the api;
when one of a file's requests fails, the others are cancelled. A `429` is asked again
once after its `Retry-After` (at most 5 s). The `wizard_config_content_safety`
gauge is 1 while the check is required, and `wizard_uploads_content_checked`
counts the results (`allowed`, `refused`, `too_large`, `uncheckable`, `no_text`,
`not_checked` for audio, `unavailable`).

## Deploy

1. Create a Content Safety resource in an EU region (for example Sweden Central)
   on the S0 tier (the free tier answers five requests a second, too few for
   several users at once) and note its endpoint and a key.
2. Put the key in a Secret and point the api at it:

```bash
oc create secret generic wizard-v2-content-safety -n <project> --from-literal=key=<key>
oc set env deployment/wizard-v2-s4-api -c wizard-v2-s4-api \
  WIZARD_CONTENT_SAFETY_ENDPOINT=https://<name>.cognitiveservices.azure.com \
  --from=secret/wizard-v2-content-safety --prefix=WIZARD_CONTENT_SAFETY_ --keys=key
```

The second command sets `WIZARD_CONTENT_SAFETY_KEY` from the Secret. Set the
variables with `oc set env`, not by applying `deployment-api.yaml`. Each upload
then costs one image request, or one text request per 10,000 characters.
