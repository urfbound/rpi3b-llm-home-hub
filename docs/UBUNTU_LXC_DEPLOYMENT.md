# Ubuntu Proxmox LXC deployment checkpoint

Home Hub now targets a systemd-based Ubuntu Proxmox LXC as well as the original
Raspberry Pi OS host. The application remains LAN-only. Waitress binds to
`127.0.0.1:8080` inside the container; Caddy may serve household HTTPS in the
same container. No local model runtime is needed for the planned setup.

## Container requirements

- Use an Ubuntu system container with systemd running. The installer checks for
  this before changing the system. A regular login with `sudo` is required;
  the installer refuses a root login. On a fresh Ubuntu container, create that
  account and install `sudo` from the root console first.
- Provide Python 3.11 or newer, `python3-venv`, `git` or a transferred release
  bundle, outbound package access during installation, and enough persistent
  storage for `/var/lib/homehub` and backups. The installer can offer to add
  `python3-venv` if it is missing.
- Give the container a stable LAN address and a local DNS name before enabling
  Caddy. Allow household clients to reach only its HTTPS port. Keep the
  Waitress port private and avoid public port forwarding.
- Allow the container to reach the agent node's chosen TCP port. Configure the
  agent node to accept the container's IP, and keep that API on a trusted LAN
  or behind HTTPS. Do not expose an unauthenticated model API to the Internet.
- Preserve `/etc/homehub/homehub.env`, `/var/lib/homehub`, and Caddy's CA data
  across container recreation. Home Hub's verified backups complement any
  Proxmox container snapshots; snapshots alone do not replace app backups.

## Remote Chat API

**Admin → App-wide model template** configures the provider, default model, and
optional model overrides for RSS summaries and digests, answers from document
excerpts, and poster event proposals. Leave the override blank to reuse the
default model. Ollama tasks sharing a model share its context window and
keep-warm time. Save a model selection, then configure those values once per
model in **Shared runtime settings** under the **App-wide model template**.
Task forms display the inherited values. Set keep-alive to `-1` to keep the
model loaded indefinitely, or `0` to unload it after each request. **Reset
all to defaults** clears advanced model options without changing selections.
Temperature, thinking, and generation token limits can be overridden per
task. The distinct-model limit is one
unless the admin raises it (up to four). Home Hub validates model availability
when saving the template and when enabling Chat in **Chat settings**.
This is not a RAM limit or an Ollama model-install limit. For the 8 GB CPU
node, start with one configured model and one loaded Ollama model; set
`OLLAMA_MAX_LOADED_MODELS=1` and `OLLAMA_NUM_PARALLEL=1` on the Ollama node,
not on Home Hub. See the [Ollama concurrency
settings](https://docs.ollama.com/faq#how-does-ollama-handle-concurrent-requests).

For an installation without an inference server, set `HOMEHUB_INFERENCE=0`
in `/etc/homehub/homehub.env` and restart Home Hub. Model discovery, Chat
requests, and scheduled RSS digests stop; their settings and history stay
in the database. RSS refresh and local document search do not need inference.
For a filename-only document vault, also set `HOMEHUB_DOCUMENT_INDEXING=0`.
This pauses extraction and content search, including Chat access to indexed
text. Originals, existing indexes, and pending opt-ins are retained.

To process opted-in document jobs automatically, set
`HOMEHUB_SCHEDULE_DOCUMENT_INDEXING=1` in the service environment and restart.
The app processes one queued document per background check (about once a minute),
in a bounded subprocess. No additional daemon or inference server is needed.
Leave this variable unset, or set it to `0`, for manual-only indexing.

EPUB imports are local and need no extra system packages. The vault accepts
unencrypted EPUBs with UTF-8 text sections (8 MiB per upload) and indexes
up to 1 MiB of text from the first 128 sections in reading order. Source
markup is never rendered and external resources are not fetched. PDFs and
EPUBs can be searched without enabling Chat.

For scanned PDFs, install the Ubuntu packages `poppler-utils`,
`tesseract-ocr`, and `tesseract-ocr-eng` on the Home Hub LXC, then set
`HOMEHUB_DOCUMENT_OCR=1` and restart. This adds local English OCR for up to
the first four pages of opted-in PDFs that have no extractable text in the
normal indexing window. The same worker handles scheduled and manual jobs.
For an older scan marked “No extractable text,” save its document settings
with **Index text** checked to queue it again. Leave OCR unset or set it to
`0` to skip OCR while retaining embedded-text extraction and existing search
results. Neither stage sends the document or images to an inference server.
For the live smoke test, leave inference disabled and upload a two-page
image-only test PDF with a distinctive printed phrase on page two. Enable
**Index text**, allow a background check to run, and search for the phrase.
Confirm **Page 2** displays for the owner but not another account. Compare
peak memory and elapsed time while indexing with the idle service, then
disable indexing and confirm that filename search and downloads still work.

### Optional image OCR

PNG and JPEG originals can be stored without OCR. For local English image
search, install `tesseract-ocr` and `tesseract-ocr-eng` plus the optional
Python `image-ocr` extra (Pillow) in the service virtual environment.
For an existing standard install, add Pillow with
`sudo /opt/homehub/.venv/bin/python -m pip install 'Pillow>=12,<13'`.
In **Admin → Wizard & OCR**, check **Enable local image OCR** and save.
The same scheduled check or manual `index-documents` command processes
opted-in images. This does not require
Poppler or a model server. The worker accepts up to 16 megapixels for OCR
and reduces the longest side to at most 1600 pixels. Turning the switch off
pauses those jobs and hides OCR hits while keeping originals and indexes.

To verify the feature on the LXC, opt a private PNG or JPEG with a distinctive
printed phrase into indexing, then search for it as the owner and a second
account. Disable image OCR in Admin and confirm the hit disappears and the
original still downloads. Measure peak memory and elapsed time on a
representative receipt or poster.

#### Troubleshoot poor Wizard OCR

In **Admin → Wizard & OCR**, enable **Show Wizard diagnostics** and save. It
is off by default and applies household-wide to private Local OCR, Vision LLM,
and text reviews. Turning it off hides the previews and metrics but does not
change analysis or erase them from an unexpired review.

- Compare **Text extracted from the document** with the photo, paying special
  attention to fractions, units, and ingredient lines. Check **Additional text
  not sent to the model**: if the missing lines are there, OCR found them but
  the excerpt limit kept them out of analysis. If the excerpt is correct but
  no draft appears, check **Model output and thinking** and try the
  **Recipe** route instead of **Auto**.
- If OCR misreads the source, retake it straight-on under even lighting and
  crop out the surroundings, keeping a small margin. Photograph separate
  recipe pages or columns as separate images when small print or reading
  order is the problem. The app reduces the longest side to 1600 pixels and
  uses grayscale and English recognition.
- To isolate the OCR on the LXC, run these on a representative local photo.
  The first command uses Home Hub's image preparation and OCR without a
  model call. The Tesseract commands compare the original with automatic
  layout and single-block layout; use the latter only for a single block.

```sh
/opt/homehub/.venv/bin/python -m homehub.pdf_text --image < recipe.jpg
tesseract recipe.jpg stdout -l eng --psm 3
tesseract recipe.jpg stdout -l eng --psm 6
```

Compare results against the printed ingredients and quantities before
changing the defaults. See [Tesseract's quality guide](https://tesseract-ocr.github.io/tessdoc/ImproveQuality.html)
for deskewing, contrast, and layout troubleshooting.

### Optional Wizard vision analysis

In **Admin → Wizard & OCR**, enable automatic Wizard analysis and set
**Wizard image analysis** to **Vision LLM**. This is a household-wide setting
for new Wizard photo submissions. Select **Use App-wide default** if your
default model can read images, or choose an installed vision model such as
`gemma4:e2b` on the configured native Ollama node. If it differs from all of
your other selected models, raise the distinct-model limit in the
**App-wide model template** if needed.
Install Pillow in the Home Hub service environment as above; vision does not
require Tesseract. Chat and document indexing must still be enabled. Native
Ollama is required for vision; the OpenAI-compatible provider can still be used
for text-only analysis.

Open **Vision model options** for thinking, temperature, context length,
generation limit, and keep-warm settings. In **Vision prompts (advanced)**, admins can edit
the shared photo-reading instructions and the prompts for each route, then
save or restore individual defaults or all defaults. **Preview saved prompts**
shows the assembled instructions, including the fixed untrusted-input rules,
without running inference. These edits do not change
the Local OCR or text-only upload paths. Home Hub sends only resized,
metadata-free copies (up to four photos, 1600 pixels on the longest side,
16 megapixels per input). The vision model reads the photos; classification
and drafting use its text without resending the images. Nothing is saved to
Calendar, Recipes, or Flyers without review. Changing the setting does not
opt older uploads into photo transmission. Switching back to **Local OCR**
stops vision work that has not yet sent images; a request already sent to the
model cannot be recalled. PDF extraction and Documents image indexing are
unchanged.

On the LXC, turn on Wizard diagnostics and submit the same poster, recipe,
and flyer in both modes. Check
dates, units, and offer conditions against each original, including a grouped
submission and a photo with no readable text. Compare the review's elapsed
time and token totals, and measure peak RSS on the LXC and inference node.

### Optional poster event proposals

In **Admin → Wizard & OCR**, check **Enable automatic Wizard analysis** and
save. This needs document indexing and Chat with a model selected. For
indexed poster suggestions, also enable local image OCR. Admin changes take effect without
restarting the service. Unsaved settings use the existing
`HOMEHUB_POSTER_EVENTS` and `HOMEHUB_IMAGE_OCR` defaults; once saved, the
Admin choices take precedence. Inference and document indexing deployment
switches still apply. Uploads saved for manual review while analysis was
off can be rerun using **Analyze again** before they expire.

On an indexed image you own, choose **Suggest calendar events** to send limited
recognized text to the configured Chat model; this action never sends the
image. Use a poster with a spelled-out English date and year (or an ISO
date). Compare the proposed dates and times to the poster, then use
**Review in Calendar** to edit or save. Drafts are private by default,
expire after ten minutes, and are not added to Chat history. Turning either
inference or poster proposals off disables the action.

In **Admin → App-wide model template**, select either **Ollama on another node** or
**OpenAI-compatible API on another node**. Enter an origin with scheme, host,
and port, such as `http://192.168.1.50:11434` or
`https://agent.home.arpa:8443`. Home Hub discovers models using `/api/tags`
or `/v1/models`, respectively, and sends conversation messages to `/api/chat`
or `/v1/chat/completions`. Ordinary replies stream into the current Chat view;
read-only tool requests use complete messages so tool calls can be validated
and bounded before the next model call.

HTTP is accepted for loopback or private-LAN addresses and local hostnames;
other hostnames require HTTPS. Remote API calls ignore system proxy settings
and refuse redirects so prompts and credentials stay at the configured origin.
For an API that requires a bearer token, set `HOMEHUB_CHAT_API_KEY` in the
private `/etc/homehub/homehub.env` file and restart `homehub.service`. The
token is not stored in the database or shown in Admin settings. Use HTTPS
when a bearer token crosses the network.

Chat remains disabled by default. Its optional data tools remain off by
default and enforce the signed-in user's read permissions and result limits.
They cover lists, recipes, calendar events, and cached weather; a separate
clock tool returns the Home Hub host's local date and time. The chat-history
tool can read only the requesting user's own chats, including when the
requester is an admin.
Enabling the tools sends permitted results to the selected agent node. The
remote node must support OpenAI-style function calls or Ollama tools to use
that feature. No Chat tool can modify household data.

## Live validation before household use

On the target LXC, verify a clean install and a backup-preserving upgrade,
the web, backup, and RSS systemd units, Caddy HTTPS, database ownership,
restore, and uninstall preservation choices. Confirm that the service starts
with its systemd sandbox settings, that only intended ports are reachable,
and that the Admin page discovers models from the agent node. Send a normal
prompt and a read-only tool prompt, inspect streamed text and final history,
then test endpoint failure and recovery. Review answer quality before enabling
Chat for the household. Resource readings from `/proc` may reflect the
Proxmox host rather than the LXC limits; compare them with Proxmox's container
metrics during the checkpoint.
