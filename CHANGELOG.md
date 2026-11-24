# Changelog

## Unreleased — 0.1.0

- Support explicit `--model d3llm-llada`, the d3LLM-LLaDA 8B text diffusion
  model, through one owned `kilix-chat serve` child.
  - It runs on a free loopback port in its own process group, and Avatar
    speaks to it with its Ollama transport.
  - The model file comes from the shared diffusion folder or `--model-file`.
    It is refused when it is missing, the wrong size or a symlink, and nothing
    is downloaded.
  - `KILIX_AVATAR_CHAT_MAX_TOKENS` and `KILIX_AVATAR_CHAT_DEVICE` are bounded
    opt-ins.
  - kilix-chat's error text, such as "not enough free GPU memory", reaches
    the chat. A foreign Ollama server's text still does not.
  - Shutdown stops the child's whole process group.
- Support explicit `--model qwen-0.8b-no-loop-02` through one owned
  `kilix-llm serve` child on a free loopback port. It runs on CPU with
  thinking off unless `KILIX_AVATAR_LLM_GPU_LAYERS` opts in, and shares
  Bonsai's bounded, cancellable stream reader. `--model-file` selects an
  installed copy; otherwise kilix-llm's store is used. A missing or
  wrong-size file names the model wizard (`kilix models install`), and nothing
  is downloaded. Shutdown stops the whole child process group, including a
  llama-server that outlives kilix-llm's launcher.
- Before that `serve`, run `kilix-llm build --if-needed` for the matching
  backend, so the serve start timeout only covers loading. Provisioning
  compiles nothing. When the first chat with the model has to build the
  runtime (minutes on a small CPU, once), Avatar shows "Building kilix-llm's
  CPU runtime for first use". The build has its own hour-long limit, and
  cancelling or closing the session stops the compiler's process group. A
  missing model file is still refused before anything is built.
- Add a saved 0–100% Avatar conversation-volume slider with dragging, wheel
  and keyboard controls, including changes during playback. Keep shared
  system-announcement and intro/outro gain separate.
- Find the managed voice runtime when a desktop launch omits the local bin
  directory from PATH, restoring both speech and its mouth-animation events.
- Make the default face animation morph corresponding features before texture
  blending. Blink and gaze geometry preserve the emotional brows without
  doubled eyes; ear/flame geometry replaces translucent head overlays.
- Keep mouth masks below the eyes, handle interrupted expression changes
  continuously, and cache three independent face regions within the 16 MiB cap.
  Decode 60 MiB of artwork instead of 120 MiB.
- Support explicit `--model bonsai-8b` using the installed Kilix Bonsai CPU
  runtime, with owned-child cleanup and cancellable, bounded streaming.
- Replace random chat mouth changes with bounded, phrase-specific estimated
  syllable cues, closed-mouth pauses, playback gating and smooth pose transitions.
- Cache display-sized masked plates within 16 MiB and crossfade sprites through
  soft-raster without allocating a full frame for each expression combination.
- Add an offline storyboard renderer for repeatable animation comparisons and
  render CPU measurements; isolate test wizard state from the running desktop.
- Follow the configured system voice, including kilix-female-02, instead of
  choosing Kristin through an Avatar-specific model-sizing policy.
- Render color emoji from installed bitmap fonts in chat history; show a
  visible fallback for unsupported characters instead of dropping them.
- Use the evaluated Qwen3 4B Instruct chat model as the default when live
  CPU-only sizing fits; request its exact Ollama tag on first use if absent,
  verify the installed identity, and keep automatic turns on CPU after a
  longer-history Vulkan device-memory failure on this hardware.
- Keep automatic model selection fail-closed if a later live sizing check
  withdraws its recommendation; never silently choose another installed model.
- Delegate managed Avatar chat's automatic model choice to Kilix Ollama's
  installed-only, identity-bound live selector, including models beyond the
  on-screen picker limit; do not fall back to another installed model. Keep an
  explicitly selected managed model visible beyond that limit as well. Fail
  closed if the managed selector drifts from Avatar's evaluated Qwen3 default.
- Give distinct first-run guidance for a missing model sizer, a conflicting
  installed Qwen3 tag, and a sizing report that does not confirm CPU fit.
- Add a conservative `make uninstall` that removes only version-shipped files
  and leaves user data and unrecognized files intact.
- Let Stop cancel a first-use model pull and recover through Retry without
  treating an abandoned discovery as ready or suggesting the user can send yet.
- Prefer installed Piper Kristin for avatar speech when live model sizing says
  its CPU profile fits; keep explicit providers and shared settings intact.
- Add development typed chat with a private session helper, explicit local
  Ollama selection, streamed answers, cancellation, opt-in private history,
  Unicode font rendering, editable drafts, and a scrolling transcript.
- Add ordered automatic spoken replies with owned-turn cancellation, bounded
  phrase scheduling, mute/retry controls and compatibility mouth animation.
  Text chat stays available without a compatible voice daemon.
- Add isolated controller, native-bridge, terminal keyboard/mouse and owned-voice
  tests. Existing standalone speaking mode is preserved.
- Preserve conversation state across save/reset failures and reconcile Stop
  with an answer committed just before cancellation.
- Show elapsed generation time and keep the avatar visible in narrow chat views.
- Clarify in the composer footer that Enter sends only after an active reply
  finishes; drafts typed during a reply remain intact.
- Separate piped initial text from controlling-terminal input and reject
  non-finite timing arguments.
- Add the Kilix-only terminal-native speaking avatar vertical slice.
- Add eight emotional states and localized seven-viseme, blink, gaze, ear, and
  flame-forelock composition from the approved 35-image head pack.
- Add fixed-step breathing, head spring, gaze, blink, ear, forelock, and ember
  motion with deterministic full, reduced, and mouth-only modes.
- Add interactive text entry, bracketed paste, stdin and CLI speech submission.
- Integrate the existing `kilix-voice` daemon as the single audio owner with
  explicit provider, voice, rate, stop, failure, and silent-mode behavior.
- Add deterministic headless rendering, state/unit tests, black-box render
  checks, sanitizer builds, public attribution, and exact dependency records.

Precise played-sample viseme timing, the private automation socket, installed
Kilix catalog integration, and the later character packs remain future work.
