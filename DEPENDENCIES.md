# Build dependencies

Kilix Avatar currently compiles the reviewed C sources of three sibling Kilix
components into its selected build directory. It does not modify those checkouts.

| Component | Tested source revision | Make override | Runtime/build role |
| --- | --- | --- | --- |
| `kitty-terminal-session` | `b6b4e1e4b6933d60bfc919a90d8e1f6f86b20e77` | `KITTY_TERMINAL_SESSION_DIR` | terminal lifecycle, input, resize and Kitty framebuffer presentation |
| `soft-raster` | `2c3a1008b82456a6d96c1c65557e4e396ffcb61c` | `SOFT_RASTER_DIR` | deterministic premultiplied CPU composition and UI primitives |
| `kilix-assets` in `kilix-game-sdk` | SDK `3fc7d8b624385aa070da0acd0720b063becfcc12` | `KILIX_ASSETS_DIR` | bounded PNG decode and asset safety |

Release clones use the pinned `third_party` submodules. Run `git submodule update --init --recursive` before building. The fallback `SOURCE_HOME=../..` matches the GPU Terminal workspace layout.
Every path can be set explicitly:

```sh
make \
  KITTY_TERMINAL_SESSION_DIR=/path/to/kitty-terminal-session \
  SOFT_RASTER_DIR=/path/to/soft-raster \
  KILIX_ASSETS_DIR=/path/to/kilix-game-sdk/kilix-assets
```

The Makefile consumes the selected directories as provided and never fetches
dependencies. Ordinary builds do not enforce these revisions. Run
`make verify-dependencies` before a release build to require the three exact
recorded Git revisions and no local source changes in the selected directories.
Native and render tests cover the source selection above; this read-only check
does not assert whole-provider or OS release qualification.

Link-time system dependencies are libc, libm, pthreads, zlib, FreeType, and
fontconfig (discovered through `pkg-config`). Chat additionally launches the
installed Python 3 helper; its explicit loopback Ollama adapter uses only the
Python standard library. The optional managed adapter requires an installed
`kilix_ollama` package with its `default_chat` selector API. Development
integration was tested against a provisional sibling checkout based on
`ab46d5ac2f155a692a2a5449e365b905a92ac0d1`; that Git revision alone does
not contain the selector, so no managed dependency revision is release-pinned
yet. The adapter does not bypass that client's runtime qualification or require
a source-tree `PYTHONPATH` when installed. In managed mode,
automatic model choice calls `kilix_ollama.default_chat.select_default_chat_model`
on the complete installed inventory; it does not use Avatar's local-server
fallback or pull path. Avatar also rejects a managed selector that returns a
different model from its evaluated Qwen3 default. The selected default remains
visible in Avatar's bounded 64-model picker even if it appears later in the
managed inventory.

Speech is a local protocol integration rather than a linked C dependency.
The installed companion supplies `kilix-voiced` and its matching private
`voicelib` package, including the shared path resolver. Chat requires the
negotiated `owned-speech/v1` capability with `owned-speak`, `owned-status` and
`owned-stop`; the daemon's version string alone is not sufficient. An older or
unavailable daemon disables automatic chat speech, not text generation.
Standalone speaking mode retains its existing legacy protocol behavior.
Default chat requires a sibling or installed `plebian-model-sizer recommend
avatar-chat` report. It requests only the pinned Qwen3 0.6B Q4_K_M tag
from the existing loopback Ollama service when absent, then verifies the
installed digest and byte size before use. A missing/older sizer, a non-fit,
or a conflicting installed tag fails closed; it never chooses the first
installed model as an automatic fallback. The sizer report itself is read-only
and cannot install or admit a model. Avatar's automatic default asks Ollama
for CPU execution, matching the sizer's CPU-only fit contract; explicit model
and endpoint choices do not inherit that override.
For its Piper default, the avatar reads the companion `kilix-tts --recommend
--json` live model-sizer report. It requires the installed Kristin CPU profile
to have an `estimated-fit` inference verdict; the sizer does not itself select
the avatar provider. Older companions without this read-only action fall back
to the daemon's `auto` setting. No sizing action installs a model or changes
shared settings.
