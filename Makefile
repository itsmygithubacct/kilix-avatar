PROJECT := kilix-avatar
VERSION := 0.1.0-dev
BUILD_DIR ?= build
PREFIX ?= /usr/local
DESTDIR ?=
SOURCE_HOME ?= $(abspath ../..)

KITTY_TERMINAL_SESSION_DIR ?= $(if $(wildcard third_party/kitty-terminal-session/Makefile),$(CURDIR)/third_party/kitty-terminal-session,$(SOURCE_HOME)/kilix-modules/kitty-terminal-session)
SOFT_RASTER_DIR ?= $(if $(wildcard third_party/soft-raster/Makefile),$(CURDIR)/third_party/soft-raster,$(SOURCE_HOME)/kilix-modules/soft-raster)
KILIX_ASSETS_DIR ?= $(if $(wildcard third_party/kilix-game-sdk/kilix-assets),$(CURDIR)/third_party/kilix-game-sdk/kilix-assets,$(SOURCE_HOME)/games/kilix-game-sdk/kilix-assets)

CC ?= cc
INSTALL ?= install
PYTHON ?= python3
PKG_CONFIG ?= pkg-config

KITTY_FRAMEBUFFER_DIR := $(KITTY_TERMINAL_SESSION_DIR)/third_party/kitty-framebuffer
KITTY_INPUT_DIR := $(KITTY_TERMINAL_SESSION_DIR)/third_party/kitty-input
KITTY_KEYBOARD_DIR := $(KITTY_INPUT_DIR)/third_party/kitty_keyboard

CPPFLAGS += -D_DEFAULT_SOURCE -D_POSIX_C_SOURCE=200809L -Iinclude \
    $(shell $(PKG_CONFIG) --cflags freetype2 fontconfig) \
	-I$(KITTY_TERMINAL_SESSION_DIR)/include \
	-I$(KITTY_FRAMEBUFFER_DIR)/include \
	-I$(KITTY_INPUT_DIR)/include \
	-I$(KITTY_KEYBOARD_DIR)/include \
	-I$(SOFT_RASTER_DIR)/include -I$(KILIX_ASSETS_DIR)/include
WARNINGS := -Wall -Wextra -Wpedantic -Wconversion -Wshadow \
	-Wstrict-prototypes -Wmissing-prototypes -Wformat=2 -Werror
CFLAGS ?= -O2 -g
override CFLAGS += -std=c11 -pthread $(WARNINGS)
LDLIBS += -lz -pthread -lm $(shell $(PKG_CONFIG) --libs freetype2 fontconfig)
DEPFLAGS := -MMD -MP

APP_SOURCES := src/main.c src/app.c src/assets.c src/motion.c src/animation.c src/render.c \
	src/speech.c src/ui.c src/chat.c src/chat_ui.c src/text.c
APP_OBJECTS := $(patsubst src/%.c,$(BUILD_DIR)/%.o,$(APP_SOURCES))
PROVIDER_OBJECTS := \
	$(BUILD_DIR)/provider/kitty_terminal_session.o \
	$(BUILD_DIR)/provider/kitty_framebuffer.o \
	$(BUILD_DIR)/provider/kitty_input.o \
	$(BUILD_DIR)/provider/kitty_input_posix.o \
	$(BUILD_DIR)/provider/kitty_keyboard.o \
	$(BUILD_DIR)/provider/kitty_keyboard_posix.o \
	$(BUILD_DIR)/provider/soft_raster.o \
	$(BUILD_DIR)/provider/kilix_assets.o
APP := $(BUILD_DIR)/kilix-avatar
TEST := $(BUILD_DIR)/test-avatar
TEST_OBJECT := $(BUILD_DIR)/test_avatar.o
CHAT_TEST := $(BUILD_DIR)/test-chat
DEPS := $(APP_OBJECTS:.o=.d) $(PROVIDER_OBJECTS:.o=.d) $(TEST_OBJECT:.o=.d) $(BUILD_DIR)/test_chat.d

.PHONY: all art-check art-normalize check-dependencies clean install sanitize test uninstall verify-dependencies
.PHONY: animation-preview

SESSION_FILES := $(BUILD_DIR)/session/kilix_avatar_codex.py $(BUILD_DIR)/session/kilix_avatar_microphone.py $(BUILD_DIR)/session/kilix_avatar_session.py $(BUILD_DIR)/session/kilix_avatar_voice.py $(BUILD_DIR)/session/kilix_avatar_models.py $(BUILD_DIR)/session/kilix_avatar_bonsai.py $(BUILD_DIR)/session/kilix_avatar_kilix_llm.py $(BUILD_DIR)/session/kilix_avatar_kilix_chat.py $(BUILD_DIR)/session/kilix_avatar_preferences.py
INSTALL_ART_REL := $(patsubst assets/art/runtime/%,%,$(shell find assets/art/runtime/kilix -type f -name '*.png' | sort))
INSTALL_ART_TARGETS = $(addprefix $(DESTDIR)$(PREFIX)/share/kilix-avatar/art/runtime/,$(INSTALL_ART_REL))

all: check-dependencies $(APP) $(SESSION_FILES)

check-dependencies:
	@$(PKG_CONFIG) --exists freetype2 fontconfig || { echo "FreeType and fontconfig development packages are required" >&2; exit 1; }
	@test -f "$(KITTY_TERMINAL_SESSION_DIR)/include/kitty_terminal_session.h" \
		|| { echo "missing kitty-terminal-session at $(KITTY_TERMINAL_SESSION_DIR)" >&2; exit 1; }
	@test -f "$(SOFT_RASTER_DIR)/include/soft_raster.h" \
		|| { echo "missing soft-raster at $(SOFT_RASTER_DIR)" >&2; exit 1; }
	@test -f "$(KILIX_ASSETS_DIR)/include/kilix_assets.h" \
		|| { echo "missing kilix-assets at $(KILIX_ASSETS_DIR)" >&2; exit 1; }

# Optional release preflight. Ordinary development builds can use other source
# checkouts; this target proves the documented tested revisions are selected.
verify-dependencies: check-dependencies
	$(PYTHON) tools/verify_dependencies.py \
		--kitty-terminal-session "$(KITTY_TERMINAL_SESSION_DIR)" \
		--soft-raster "$(SOFT_RASTER_DIR)" \
		--kilix-assets "$(KILIX_ASSETS_DIR)"

$(BUILD_DIR) $(BUILD_DIR)/provider:
	mkdir -p $@

$(BUILD_DIR)/%.o: src/%.c include/kilix_avatar.h src/avatar_internal.h | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(TEST_OBJECT): tests/test_avatar.c include/kilix_avatar.h | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/test_chat.o: tests/test_chat.c src/chat.h | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(CHAT_TEST): $(BUILD_DIR)/test_chat.o $(filter-out $(BUILD_DIR)/main.o,$(APP_OBJECTS)) $(PROVIDER_OBJECTS)
	$(CC) $(CFLAGS) $(LDFLAGS) $^ $(LDLIBS) -o $@

animation-preview: $(BUILD_DIR)/animation-preview

$(BUILD_DIR)/animation-preview: tools/animation_preview.c $(filter-out $(BUILD_DIR)/main.o,$(APP_OBJECTS)) $(PROVIDER_OBJECTS)
	$(CC) $(CPPFLAGS) -Isrc $(CFLAGS) $(LDFLAGS) $^ $(LDLIBS) -o $@

$(BUILD_DIR)/provider/kitty_terminal_session.o: \
	$(KITTY_TERMINAL_SESSION_DIR)/src/kitty_terminal_session.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/kitty_framebuffer.o: \
	$(KITTY_FRAMEBUFFER_DIR)/src/kitty_framebuffer.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/kitty_input.o: \
	$(KITTY_INPUT_DIR)/src/kitty_input.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/kitty_input_posix.o: \
	$(KITTY_INPUT_DIR)/src/kitty_input_posix.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/kitty_keyboard.o: \
	$(KITTY_KEYBOARD_DIR)/src/kitty_keyboard.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/kitty_keyboard_posix.o: \
	$(KITTY_KEYBOARD_DIR)/src/kitty_keyboard_posix.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/soft_raster.o: \
	$(SOFT_RASTER_DIR)/src/soft_raster.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(BUILD_DIR)/provider/kilix_assets.o: \
	$(KILIX_ASSETS_DIR)/src/kilix_assets.c | $(BUILD_DIR)/provider
	$(CC) $(CPPFLAGS) $(CFLAGS) $(DEPFLAGS) -c $< -o $@

$(APP): $(APP_OBJECTS) $(PROVIDER_OBJECTS)
	$(CC) $(CFLAGS) $(LDFLAGS) $^ $(LDLIBS) -o $@

$(BUILD_DIR)/session/%.py: session/%.py
	$(INSTALL) -d $(BUILD_DIR)/session
	$(INSTALL) -m 0644 $< $@

$(TEST): $(TEST_OBJECT) $(BUILD_DIR)/motion.o $(BUILD_DIR)/animation.o
	$(CC) $(CFLAGS) $(LDFLAGS) $^ -lm -o $@

art-check:
	$(PYTHON) tools/validate_art_pack.py

art-normalize:
	$(PYTHON) tools/normalize_runtime_alpha.py
	$(PYTHON) tools/build_art_manifest.py
	$(PYTHON) tools/validate_art_pack.py

test: export GPU_TERMINAL_HOME := $(abspath $(BUILD_DIR))/test-home
test: export KILIX95_STATE_HOME := $(abspath $(BUILD_DIR))/test-wizard-state
test: check-dependencies art-check $(APP) $(TEST) $(CHAT_TEST) $(SESSION_FILES)
	$(TEST)
	mkdir -p $(BUILD_DIR)/test-tmp $(BUILD_DIR)/test-cache
	XDG_CACHE_HOME=$(abspath $(BUILD_DIR))/test-cache $(CHAT_TEST)
	TMPDIR=$(abspath $(BUILD_DIR))/test-tmp XDG_CACHE_HOME=$(abspath $(BUILD_DIR))/test-cache PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_smoke.py $(APP)
	TMPDIR=$(abspath $(BUILD_DIR))/test-tmp XDG_CACHE_HOME=$(abspath $(BUILD_DIR))/test-cache PYTHONDONTWRITEBYTECODE=1 KVA_CHAT_TEST_BINARY=$(abspath $(CHAT_TEST)) KVA_CHAT_APP=$(abspath $(APP)) $(PYTHON) tests/test_session.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_microphone.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_voice.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_volume.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_models.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_bonsai.py
	TMPDIR=$(abspath $(BUILD_DIR))/test-tmp PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_kilix_llm.py
	TMPDIR=$(abspath $(BUILD_DIR))/test-tmp PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_kilix_chat.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) tests/test_codex.py
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m unittest discover -s tests -p test_live_chat.py
	TMPDIR=$(abspath $(BUILD_DIR))/test-tmp PYTHONDONTWRITEBYTECODE=1 KVA_INSTALL_BUILD_DIR=$(abspath $(BUILD_DIR)) KVA_INSTALL_SOURCE_HOME=$(SOURCE_HOME) $(PYTHON) tests/test_install.py

sanitize: check-dependencies
	$(MAKE) BUILD_DIR=$(BUILD_DIR)/sanitize \
		CFLAGS='-O1 -g3 -fno-omit-frame-pointer \
		-fsanitize=address,undefined' \
		LDFLAGS='-fsanitize=address,undefined' test

install: all
	$(INSTALL) -d $(DESTDIR)$(PREFIX)/bin \
		$(DESTDIR)$(PREFIX)/lib/kilix-avatar \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/art/runtime \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/licenses
	$(INSTALL) -m 0755 $(APP) $(DESTDIR)$(PREFIX)/bin/kilix-avatar
	$(INSTALL) -m 0644 $(wildcard session/kilix_avatar_*.py) $(DESTDIR)$(PREFIX)/lib/kilix-avatar/
	cp -R assets/art/runtime/kilix \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/art/runtime/
	chmod -R u=rwX,go=rX \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/art/runtime/kilix
	$(INSTALL) -m 0644 README.md CHANGELOG.md DEPENDENCIES.md VERSION \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/
	$(INSTALL) -m 0644 assets/art/kilix-head-pack.json \
		assets/ATTRIBUTION.md $(DESTDIR)$(PREFIX)/share/kilix-avatar/art/
	$(INSTALL) -m 0644 LICENSE \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/licenses/code-MIT.txt
	$(INSTALL) -m 0644 assets/LICENSE \
		$(DESTDIR)$(PREFIX)/share/kilix-avatar/licenses/art-CC-BY-NC-SA-4.0.txt

# Remove only files shipped by this source version. User data and any
# unrecognized files in the installation prefix remain untouched.
uninstall:
	@resolved_prefix=$$(realpath -m -- "$(PREFIX)") || exit 1; \
		test -n "$(PREFIX)" && test "$$resolved_prefix" != / || { echo "Refusing an empty or root PREFIX" >&2; exit 1; }
	$(RM) -- "$(DESTDIR)$(PREFIX)/bin/kilix-avatar" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_codex.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_session.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_voice.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_preferences.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_models.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_bonsai.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_kilix_llm.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_kilix_chat.py" \
		"$(DESTDIR)$(PREFIX)/lib/kilix-avatar/kilix_avatar_microphone.py" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/README.md" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/CHANGELOG.md" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/DEPENDENCIES.md" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/VERSION" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/art/kilix-head-pack.json" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/art/ATTRIBUTION.md" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/licenses/code-MIT.txt" \
		"$(DESTDIR)$(PREFIX)/share/kilix-avatar/licenses/art-CC-BY-NC-SA-4.0.txt"
	$(RM) -- $(foreach path,$(INSTALL_ART_TARGETS),"$(path)")

clean:
	rm -rf $(BUILD_DIR)

-include $(DEPS)
