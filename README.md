# Kilix Avatar

Kilix Avatar is a native animated speaking head for Kilix terminals. The first
release stars Kilix, the fire kitten: type or paste a phrase, choose one of eight
emotions, and the approved illustrated head speaks through the local
`kilix-voice` daemon while its mouth, eyes, ears, forelock, breathing, gaze, and
embers continue at a fixed 60 Hz.

The application is local-first. Microphone input is optional and goes through
the shared voice service. It does not contact OpenAI, generate images, load a
speech model in the renderer, or own an audio device. `kilix-voiced`
remains the single speech/audio owner, and the renderer continues in silent mode
when voice support is absent.

## Build and run

Build prerequisites include a C11 compiler, zlib, FreeType and fontconfig
development packages, `pkg-config`, and Python 3 for chat and tests. The chat
font is selected from installed system fonts; missing characters use fontconfig
fallbacks when available. Installed color-emoji bitmap fonts are supported;
unsupported characters render a visible fallback glyph.

This workspace build consumes three sibling Kilix source components. Their
reviewed revisions and override variables are recorded in
[`DEPENDENCIES.md`](DEPENDENCIES.md).
For a release preflight, `make verify-dependencies` checks that those selected
source checkouts are at the documented revisions and have no local changes;
ordinary development builds do not require that check.

```sh
make -j4
./build/kilix-avatar --demo
```

For a manual or staged installation, use `make install` with the intended
`PREFIX` and optional `DESTDIR`. The matching source version's `make uninstall`
removes only its shipped files; it leaves conversation data, unknown files and
empty directories alone. An OS package manager should manage its own installs
and removals instead.

## Typed chat (development)

The native chat mode adds streamed replies, conversation history, a scrolling
transcript, and an editable multiline composer. The default uses the existing
local Ollama service at `127.0.0.1:11434`:

```sh
./build/kilix-avatar --chat
```

The shared `kilix wizard` offers a **System-local LLM** page with all four
Avatar tiers and a default chosen by the live model sizer. A completed wizard
selection becomes Avatar's default after its installed identity and current
memory fit are checked again. Declining that page disables first-use automatic
acquisition; explicit model/backend choices remain available. Pending licence
consent must be completed with `kilix wizard finish` before default chat starts.

Without a saved wizard choice, on first use, if the live Kilix model sizer estimates that the pinned Qwen3
0.6B Q4_K_M model fits and its exact tag is absent, Avatar requests a
roughly 523 MB download from the local Ollama service. Progress appears in the
status line. Stop or Escape cancels Avatar's active download request; Retry
starts a fresh discovery. Ollama may retain partial transfer data. The
installed digest and byte size must match the evaluated
checkpoint before chat can use it; a conflicting tag is never overwritten.
If sizing is unavailable or reports a non-fit, default chat fails clearly and
does not silently choose the existing 27B model. No model is bundled with the
source or downloaded at build time. The service must already be running. For
the automatic tier selector, Avatar asks Ollama for CPU execution because the
live sizer evaluates CPU fit and the host's automatic Vulkan runner has failed
on longer chat history with device-memory exhaustion. Explicit `--model` and
`--ollama URL` choices do not acquire this CPU override.

Select an existing model on a loopback Ollama server explicitly:

```sh
./build/kilix-avatar --chat --ollama http://127.0.0.1:11434 --model MODEL_NAME
```

Replace `MODEL_NAME` with an installed model name. Explicit `--ollama` and
`--model` do not download at startup; choosing a tier in the UI can download it. To use the optional `kilix_ollama` managed
client and its admission policy, pass `--managed-ollama`. Without `--model`,
Avatar delegates its default choice to Kilix Ollama's installed-only, live-sized
Qwen selector. If that exact checkpoint is unavailable or
does not fit—or the managed selector no longer returns Avatar's evaluated
default—managed chat reports the reason and does not fall back to another
installed model. The managed client never pulls implicitly. Only loopback HTTP
endpoints are accepted for the explicit adapter.
The managed selector API is still provisional in its sibling project; a
release-qualified Kilix Ollama package providing it is not yet pinned.
The local on-screen model selector cycles through four tiers (click it or press Ctrl+M):

| Choice | Model | Download size |
| --- | --- | --- |
| Low / Fast (default) | Qwen3 0.6B | 523 MB |
| Medium / Mid | Qwen3 4B Instruct | 2.5 GB |
| High / Slow | Qwen3 8B | 5.2 GB |
| Max / Slowest | locally installed Qwen 27B (`qwen3.8:27b`) | 17.7 GB |

Each selection checks the pinned identity and live CPU memory fit before loading.
Missing tiers download only when selected; Escape cancels the request. Speed
labels describe relative model sizes, not measured latency guarantees. Explicit
custom installed models remain available through `--model`. The optional managed
adapter retains its own installed-model inventory and admission policy.


Chat can speak streamed replies through a daemon advertising `owned-speech/v1`.
Avatar follows the configured system voice through provider `auto`, including
`kilix-female-02` when selected by the shared service. It does not choose a
different voice based on model sizing. Explicit `--provider`, `--voice`, and
`--rate` options still override their respective defaults. An older daemon leaves text chat usable and reports the
missing capability; the application never replaces a running daemon to upgrade
it. The separate speaking mode below remains available.

Automatic speech is on by default. `--silent` starts chat without opening a
voice connection; the Voice on/off button controls speech within the session.
Complete phrases are spoken in order, code fences are skipped, and text continues
streaming while audio is busy. Stop cancels generation and only this avatar's
speech. Muting discards queued speech; unmuting or Retry voice never replays
previous text. Voice errors do not remove the answer. Another client's audio is
not interrupted to make room; prolonged contention is reported as a voice error.
Chat has optional local microphone dictation, and no camera or autonomous tool interface.

The Avatar volume slider controls conversational speech from 0–100% (default
100%). Click, drag, or scroll over it; Tab focuses it for arrow keys (5% steps,
Shift for 1%), Home for 0%, and End for 100%. Tab or Enter returns to the composer.
Changes affect the current sentence and future replies without resynthesis;
already buffered output can take a short time to drain. The setting is saved
privately in `$XDG_CONFIG_HOME/kilix-avatar/volume.json` (normally
`~/.config/kilix-avatar/volume.json`), independently of conversation history.
Dragging saves on release. Zero silences the conversation while speech timing
continues; Voice off cancels speech and discards queued text instead.

Avatar volume never changes the system mixer, power/status announcement gain,
or intro/outro music. Those retain their separate 20% cap. The shared voice
service advertises `owned-speech-volume/v1`; an older service can still speak
at 100%, but a quieter setting requires its update rather than being ignored.

Stopping closes the active model connection immediately. The server owns its
compute workers and may take longer to release them; a stopped reply is not proof
that a slow backend has already become idle. The application does not restart a
shared model server to force cancellation.

Conversation speed depends on the installed model and hardware. A large model
can be slow even on a GPU-equipped system. The status line shows elapsed time;
Escape stops a pending turn. Only default local-service discovery can request
the one evaluated first-use download; explicit and managed backends never do.
A managed runtime that only permits diagnostics is not shown as ready to chat.
The sizing report is a resource estimate, not model-quality or release admission;
the avatar verifies the candidate's installed digest and size before using it.

Conversations are temporary by default. `--conversation NAME` opts into a private
saved history under `$XDG_STATE_HOME/kilix-avatar/conversations` (default
`~/.local/state/kilix-avatar/conversations`). Names contain letters, numbers,
hyphens and underscores. Only completed user/assistant pairs are saved; cancelled
or failed partial replies stay visibly marked in the current view but are not
sent as completed model history. A saved conversation has one writer at a time.
New Chat clears the selected history after confirmation and a successful save.
If a reply is running, New Chat stops it first; repeat after cancellation to
confirm clearing. A failed save/reset leaves prior history intact and reports
the error. If Stop races with an already saved answer, the complete answer is
retained rather than incorrectly labelled as an unsaved partial response.

- Enter sends; Shift+Enter inserts a newline. Pasting never submits.
- Arrow keys, Home/End, Backspace/Delete edit the draft; Ctrl+U clears it.
  Up/Down follow displayed lines and retain the horizontal position across short
  lines. Click inside the composer to position the caret.
- Up in an empty composer recalls the last submitted prompt.
- Escape or Ctrl+X stops a reply; Ctrl+Q or Ctrl+C exits.
- Mouse wheel or Page Up/Page Down scrolls. Jump to latest resumes following.
- Click the model name or press Ctrl+M to cycle installed models.
- New Chat or Ctrl+N requests a reset; repeat to confirm.
- Retry or F5 refreshes model discovery after a backend error.
- Ctrl+R cycles animation intensity.

Chat needs 480×420 usable pixels after the terminal's cell rounding and reserved
bottom row. Smaller windows show a resize notice and preserve the conversation
and draft. Escape/Ctrl+X still stop a reply and Ctrl+Q/Ctrl+C exit; other input is
ignored until the interface fits again.

Input is limited to 4096 UTF-8 bytes, replies to 16 KiB, and retained history to
32 completed turns. Replies are displayed as plain text. The model context is
bounded by dropping oldest complete pairs; it is not unlimited memory. Saved
history is local but not encrypted. Model output can be inaccurate.
If the backend reports that its token limit cut a reply short, the partial text
remains visible with an error and is not saved or used as completed model history.
Pending speech is cancelled; phrases already heard cannot be recalled. Edit the
question and send again to request a shorter answer.

For an offline interface preview, use `--chat --headless-frame FILE`; this does
not connect to a model or pretend that a conversation took place. Chat preview
frames require at least 480×420 pixels.

## Speaking mode

Speak with the configured system voice:

```sh
./build/kilix-avatar \
  --say "Hello from Kilix" \
  --emotion joy
```

Without `--provider`, Avatar uses `auto` and lets `kilix-voice` select its
configured engine and voice. It preserves the shared `off` setting and leaves
the voice's rate untouched unless `--rate` is supplied. For an explicit CPU
fallback, use `--provider espeak`. Explicit provider ids fail clearly when the
daemon does not support them; executable paths, model paths, and URLs are never
accepted.

If `kilix-voiced` is not already running, the avatar looks for it through
`KILIX_VOICED`, the managed voice runtime under the Kilix data directory,
`PATH`, `GPU_TERMINAL_SOURCE_HOME`, and the normal sibling
workspace layout, then starts it once. Set `--silent` for a visual-only speech
preview that never opens an audio sink.

## Controls

- Type or bracket-paste into the composer; Enter speaks the current text.
- Tab cycles emotions; F1 through F8 select them directly.
- Ctrl-X stops speech.
- Ctrl-R cycles full, reduced, and mouth-only motion.
- Escape, Ctrl-C, or Ctrl-Q exits and restores the terminal.

The eight public emotion ids are `neutral`, `joy`, `excitement`, `concern`,
`sadness`, `determination`, `surprise`, and `thoughtful`. This release contains
only `legend.kilix`; later characters are not exposed as empty controls.

Run `./build/kilix-avatar --help` for the complete CLI, including stdin,
provider/voice/rate selection, a timed demo, and asset-root overrides.

## Synchronization

Chat uses per-owned-turn playback lifecycle state, not another client's global
speaking flag. Each audible phrase is compiled once into a bounded mouth-shape
timeline. English spelling cues (including vowel groups, lip closures, `f/v`
and `th`) estimate syllable rhythm; punctuation inserts closed-mouth pauses.
Other scripts use a simple vowel-shaped approximation. The timeline begins on
observed playback, pauses across preparation gaps, and never loops after the
phrase ends. Stop, mute, stale turns and disconnection stop its animation.
The head remains visible
in a compact header on narrow chat windows. Rendering and speech control are
separated by a background worker, so synthesis and audio I/O do not run on the
render thread. The fixed 60 Hz simulation is not a guarantee of 60 displayed FPS
on every terminal transport.

These are estimated timings, not phoneme timestamps from the voice engine.
Pronunciation, spoken-text normalization and provider speed can differ from
the estimate; the status line identifies estimated mouth timing. Standalone
speech uses its existing, coarser service-status observation. No model or audio
device is opened to calculate animation.

The default renderer moves corresponding brows, lids and irises together before
blending expression textures through the shared `soft-raster` mesh compositor.
Blinks occlude the existing eyes with lids; gaze moves their irises. Expression
changes use a brief blink to hide the iris-texture handover. It never paints another
translucent eye or ear over the face. Mouth masks stay below the eyes. Rapid mood
changes finish the active transition before moving to the newest requested mood.
Syllable emphasis adds subtle head and flame movement; reduced-motion and
mouth-only modes suppress those gestures.

The forehead, eye region and muzzle cache independently, so a blink rebuilds
only the eye region and breathing reuses the surfaces. Artwork and derived
surfaces share a 16 MiB cache limit per render context, invalidated on resize.
Allocation pressure falls back to direct mesh rendering. The renderer decodes
only the fifteen emotion/mouth plates (60 MiB), rather than the former thirty
plates (120 MiB). There is no atlas of every possible expression combination.

For installed Bonsai 8B, run `kilix-avatar --chat --model bonsai-8b`. Avatar uses
the existing `bonsai-cpu` model resolver and server owner from Kilix Bonsai,
retains one CPU server for the conversation, and stops its child on exit.
Weights remain in the shared store; nothing is downloaded by this adapter.
`KILIX_BONSAI_CPU_HOME` can name the absolute `bonsai-cpu` directory when it is
outside the standard Kilix installation. Explicit `--ollama` or
`--managed-ollama` still selects that backend.

For Qwen3.5 0.8B no-loop 02, run
`kilix-avatar --chat --model qwen-0.8b-no-loop-02 [--model-file PATH]`. Avatar
starts one `kilix-llm serve` child on a free loopback port for the
conversation, on CPU (`--gpu-layers 0`) and with thinking off, and stops it
and the llama-server it starts on exit. Replies use kilix-llm's catalogue
sampler. `--model-file` names an installed copy, such as the Kilix content
asset; without it Avatar asks `kilix-llm path` for kilix-llm's own store. The
file must exist and be exactly 833592416 bytes. Avatar never downloads it.
Install it with the model wizard (`kilix models install qwen-0.8b-no-loop-02`),
which also delivers its licence notices. kilix-llm also needs its CPU
runtime (`kilix-llm build`). Avatar finds kilix-llm through `KILIX_LLM` (an
absolute executable), `KILIX_LLM_HOME` (a checkout containing its `kilix-llm`
launcher), `PATH`, `$KILIX_LLM_PREFIX/bin/kilix-llm` (where kilix-95 also
looks), then `~/.local/bin/kilix-llm`.
`KILIX_AVATAR_LLM_GPU_LAYERS=N` opts in to offloading N layers through
kilix-llm's Vulkan runtime (`kilix-llm build --backend vulkan`). Avatar's
memory sizing assumes CPU.

### d3LLM, a text diffusion model, through kilix-chat

`kilix-avatar --chat --model d3llm-llada [--model-file PATH]` talks to
[d3LLM](https://github.com/hao-ai-lab/d3LLM)-LLaDA 8B. That is LLaDA distilled to
settle many tokens per denoising step. Ollama and llama-server cannot run text
diffusion models. So Avatar starts one
[kilix-chat](https://github.com/itsmygithubacct/kilix-chat) `serve` child, on a
free loopback port with its own process group, and uses the same bounded
Ollama transport it uses for Ollama. The session stops that process group on
exit.

- **The model file** is `d3LLM_LLaDA.Q4_K_M.gguf` (4,925,226,656 bytes). Avatar
  looks for it in the shared diffusion folder: `$PUZZLLM_DIFFUSION_MODELS`,
  else `$XDG_DATA_HOME/puzzllm/diffusion`, else
  `~/.local/share/puzzllm/diffusion`. `--model-file` names another copy.
  Avatar never downloads it. Get it from puzzllm's Downloads page.
- **A missing file** is refused before kilix-chat starts, as are a wrong-size
  file and a symlink.
- **kilix-chat** is found through `KILIX_CHAT` (an absolute executable), then
  `PATH`, then `~/.local/bin/kilix-chat`. kilix-chat needs
  `llama-diffusion-cli`.
- **Reply length:** replies are 256 tokens unless `KILIX_AVATAR_CHAT_MAX_TOKENS`
  (8 to 4096) says otherwise. Each reply costs about one forward pass per
  denoising step over the whole reply, and kilix-chat's d3LLM preset uses an
  eighth as many steps as tokens.
- **Device:** `KILIX_AVATAR_CHAT_DEVICE=Vulkan1` picks the llama.cpp device.
- **Errors:** kilix-chat's own messages are shown in the chat, such as when GPU
  memory is held by another model. Errors from a foreign Ollama server are not.

## Deterministic rendering and tests

A fixed seed and timestamp produce a reproducible offline frame without a
terminal or audio device:

```sh
./build/kilix-avatar \
  --emotion determination \
  --say "Maybe we can try again." \
  --speaking \
  --frame-at 2.5 \
  --seed 42 \
  --headless-frame frame.ppm
```

Run all C state tests and black-box render checks with:

```sh
make test
make sanitize
```

The offline suite includes controller, terminal, speech-scheduler and answer-check
regressions; it does not download models or run live inference. To exercise an
already running local model, explicitly run the opt-in conversation campaign.
`--default` exercises Avatar's live-sized automatic model and CPU runner; it
may request the pinned model on first use if that model is absent:

```sh
python3 -B tests/test_live_chat.py --default \
  --output /path/outside/checkout/new-default-results
```

To keep the previous explicit endpoint/model profile instead, run:

```sh
python3 -B tests/test_live_chat.py --endpoint http://127.0.0.1:11434 \
  --model MODEL_NAME --output /path/outside/checkout/new-results
```

The output directory must be new. The campaign checks exact answers, JSON types,
numbered item counts, word limits, and small code structure without executing
generated code. Its complete answers still require factual and usefulness review;
passing automated checks is not a model-quality or release-acceptance verdict.

`make test` also binds every public PNG to its manifest size, SHA-256,
dimensions, mode, alpha contract, and declared 35-file runtime set without
rewriting the pack. Maintainers can run `make art-normalize` after deriving new
runtime plates; it gives fully transparent pixels a canonical zero RGB value,
regenerates the integrity manifest, and validates the result without changing
visible or partially transparent pixels.

The runtime decodes bounded, CRC-checked 1024×1024 PNGs through `kilix-assets`,
normalizes the approved plates to common anchors once at startup, and keeps
premultiplied render images under the pack's 192 MiB decoded-art ceiling.

For an offline animation comparison, `make animation-preview` builds a renderer
that reads a tab-separated storyboard: start seconds, end seconds, emotion,
spoken text. An empty text field is an idle scene. Run
`build/animation-preview ART_ROOT STORY.tsv WIDTH HEIGHT FRAMES` to emit raw
RGBA video at 30 fps, or add `--benchmark` for CPU timings without video output.
It uses the same state and renderer as the app; it opens no terminal or speech
service. The tool also compiles against the previous Avatar headers and objects
so both versions can render identical input for a side-by-side comparison.

## Artwork and licensing

Code and product documentation are MIT licensed. Everything under `assets/` is
CC BY-NC-SA 4.0; see [`assets/LICENSE`](assets/LICENSE) and
[`assets/ATTRIBUTION.md`](assets/ATTRIBUTION.md). The public art manifest binds
the source references, accepted generated masters, runtime derivatives,
previews, hashes, authoring method, and deterministic post-processing.

## Microphone input

Use the in-app **Mic: Off / Press / On** selector (or **Ctrl+D** to cycle modes).
It starts Off. **Press** records while you hold **Space**, then transcribes and sends on
release; **Shift+Space** inserts an ordinary space. **On** sends after three seconds of silence following
speech while the pane is focused and the model/voice is idle. It pauses while
Kilix replies, while another pane has focus, or when the UI stops responding.
**Off**, Escape, closing the app, or losing focus stops recording.

Partial recognition appears in the status line. Nonempty final transcripts are appended to any existing draft and automatically
sent. Empty, cancelled, and stale transcripts do not send. If chat cannot accept
a submission, the text remains in the composer.
Each recording is limited to 30 seconds by the current voice settings; Press
mode requires another press after the limit, while On starts another utterance.

This direct application integration needs a voice companion advertising
`owned-dictation/v1`, with a usable shared STT model and capture device. The
development companion adds owner-scoped start, stop, and short-lived recording
leases; an older companion reports the missing capability. The current trial
uses Vosk small English and Qwen3 0.6B. Speech follows the system voice. The terminal's
top-bar dictation button intentionally rejects pixel panes; use Avatar's own
Mic selector here.

## Codex companion

Choose **Codex** beside the four local tiers, or launch with
`kilix-avatar --chat --model codex`.
Codex uses the signed-in CLI and an online model; the system voice remains local.
A terminal pane opens to Avatar's right, showing the live command and execution
log. Final replies feed Avatar and its speech scheduler. Stop/Escape cancels
execution; switching models preserves the shared workspace. New chat starts a
fresh Codex thread while retaining files, memories, and historical logs.

The model dropdown uses the visible models from the installed Codex CLI's
`models_cache.json`; effort choices come from that model's supported levels.
First use defaults to **gpt-6-luna / low**. Selections are sticky across turns
and restarts until an explicit default is saved. **Set default** saves the current
model and effort as the startup choice; later temporary changes do not replace it.
All choices share `~/.local/gpu_terminal/kilix-avatar/codex/`:

- `workspace/`: working files and `memories/MEMORY.md` durable notes.
- `logs/`: prompt, JSONL execution events, stderr, replies and live pane logs.
- `thread.json`: the exact resumable Codex thread; never resumes an unrelated last session.
- `preferences.json`: last-used and explicitly saved default model/effort.

The adapter uses workspace-write execution with noninteractive approvals disabled.
Tasks requiring broader access fail with their execution details visible in the
right pane. It does not silently retry with unrestricted permissions. Turns have
a ten-minute limit. Concurrent Avatars share a lock around the workspace's thread.
The Codex CLI also maintains its own normal session history outside this repo.

Credentials stay outside the workspace and repo. Existing Codex sign-in is reused
without copying its auth file. Click **Codex setup** to reuse existing sign-in, sign in with ChatGPT, add or
replace an API key through hidden terminal input, or remove the Avatar key.
The setup check makes no paid generation and does not read or copy Codex auth
contents. API-key validity is confirmed by Codex on the first real request.
A fresh model catalog can be obtained through Codex model/list without first
starting an interactive Codex conversation.

The equivalent terminal command is the installed
helper with `--setup` (source build:
`python3 build/session/kilix_avatar_codex.py --setup`). Input is hidden.
It is stored at `~/.local/gpu_terminal/kilix-avatar/credentials/openai-api-key`
with mode 0600 inside a 0700 directory, and passed through the child environment,
never argv. Known key values are redacted from Avatar logs. Do not paste keys into
chat or memory files. `GPU_TERMINAL_HOME` relocates Avatar's storage with Kilix.

The execution adapter follows the [official Codex non-interactive interface](https://developers.openai.com/codex/noninteractive/).
