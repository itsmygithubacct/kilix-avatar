# Build dependencies

Kilix Avatar currently compiles the reviewed C sources of three sibling Kilix
components into its selected build directory. It does not modify those checkouts.

| Component | Tested source revision | Make override | Runtime/build role |
| --- | --- | --- | --- |
| `kitty-terminal-session` | `b6b4e1e4b6933d60bfc919a90d8e1f6f86b20e77` | `KITTY_TERMINAL_SESSION_DIR` | terminal lifecycle, input, resize and Kitty framebuffer presentation |
| `soft-raster` | `65d9c874ab1eff1155aeb0e1036ccd9c9e16fd73` | `SOFT_RASTER_DIR` | deterministic premultiplied CPU composition, texture meshes and UI primitives |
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

Explicit Bonsai 8B sessions use `bonsai_cpu.models` and
`bonsai_cpu.server.ChatServer` from Kilix Bonsai. The tested optional provider
revision is `024c8dd2b07b815db7aef6a1e37de5b3165d6883`, including relocated-runtime
library lookup. It resolves the existing shared model store and owns a resident
CPU child on loopback. This is a runtime integration, not a linked submodule;
`KILIX_BONSAI_CPU_HOME` selects an alternate absolute provider directory.

Explicit `qwen-0.8b-no-loop-02` sessions run the kilix-llm command line, not
its Python package. They use `kilix-llm path --model-id ID` and
`kilix-llm serve --model-id ID --host 127.0.0.1 --port N --model PATH
--gpu-layers N`; the second execs llama-server with the catalogue sampler and
`--reasoning off`. The tested kilix-llm revision is
`b26cadcdf988547bb5678ec3f0ad2932a5613b1f`, which adds that catalogue entry.
This is a runtime integration, not a linked submodule; kilix installs kilix-llm
at its own pinned revision. `KILIX_LLM` or `KILIX_LLM_HOME` selects an
alternate absolute executable or checkout.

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
Avatar's default provider is `auto`: the shared service selects the configured
system voice and rate, including `kilix-female-02` when installed and selected.
Avatar no longer invokes the voice model sizer or prefers Kristin. Explicit
provider, voice and rate selections remain available; the shared off setting
is respected.
