#include "avatar_internal.h"
#include "chat.h"

#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum {
    APP_MIN_WIDTH = 480,
    APP_MIN_HEIGHT = 320,
    APP_MAX_WIDTH = 1280,
    APP_MAX_HEIGHT = 800,
    APP_MAX_CATCHUP_STEPS = 5
};

typedef struct signal_scope {
    struct sigaction old_interrupt;
    struct sigaction old_terminate;
    struct sigaction old_hangup;
    bool installed;
} signal_scope;

static volatile sig_atomic_t app_stop_requested;
static kittyts_session *signal_session;

static void app_signal_handler(int signal_number)
{
    (void)signal_number;
    app_stop_requested = 1;
    if (signal_session != NULL) kittyts_emergency_restore(signal_session);
}

static bool signals_install(signal_scope *scope, kittyts_session *session)
{
    struct sigaction action;

    *scope = (signal_scope){0};
    (void)memset(&action, 0, sizeof action);
    action.sa_handler = app_signal_handler;
    (void)sigemptyset(&action.sa_mask);
    if (sigaction(SIGINT, &action, &scope->old_interrupt) != 0) return false;
    if (sigaction(SIGTERM, &action, &scope->old_terminate) != 0) {
        (void)sigaction(SIGINT, &scope->old_interrupt, NULL);
        return false;
    }
    if (sigaction(SIGHUP, &action, &scope->old_hangup) != 0) {
        (void)sigaction(SIGTERM, &scope->old_terminate, NULL);
        (void)sigaction(SIGINT, &scope->old_interrupt, NULL);
        return false;
    }
    app_stop_requested = 0;
    signal_session = session;
    scope->installed = true;
    return true;
}

static void signals_restore(signal_scope *scope)
{
    signal_session = NULL;
    if (!scope->installed) return;
    (void)sigaction(SIGHUP, &scope->old_hangup, NULL);
    (void)sigaction(SIGTERM, &scope->old_terminate, NULL);
    (void)sigaction(SIGINT, &scope->old_interrupt, NULL);
    scope->installed = false;
}

static bool copy_initial_text(char *destination, size_t *length,
                              const char *source)
{
    const size_t count = source != NULL ? strlen(source) : 0u;

    if (count > KVA_TEXT_CAPACITY ||
        (count > 0u && !kva_utf8_validate(source, count)))
        return false;
    if (count > 0u) (void)memcpy(destination, source, count);
    destination[count] = '\0';
    *length = count;
    return true;
}

static bool text_has_content(const char *text)
{
    while (*text != '\0') {
        if (*text != ' ' && *text != '\t' && *text != '\r' && *text != '\n')
            return true;
        ++text;
    }
    return false;
}

static bool key_letter(const kittykb_event *event, unsigned char letter)
{
    uint32_t key = event->key;
    if (key >= (uint32_t)'A' && key <= (uint32_t)'Z') key += 32u;
    return key == (uint32_t)letter;
}

static bool append_paste(char *text, size_t *length,
                         const unsigned char *bytes, size_t byte_count)
{
    size_t index;

    for (index = 0u; index < byte_count; ++index) {
        unsigned char byte = bytes[index];
        if (byte == '\n' || byte == '\r' || byte == '\t') byte = ' ';
        if (byte < 0x20u || byte == 0x7fu) continue;
        if (*length >= KVA_TEXT_CAPACITY) return false;
        text[(*length)++] = (char)byte;
    }
    text[*length] = '\0';
    return true;
}

static void cycle_motion(kva_state *state)
{
    kva_motion_mode next = state->motion_mode == KVA_MOTION_FULL
        ? KVA_MOTION_REDUCED
        : state->motion_mode == KVA_MOTION_REDUCED
              ? KVA_MOTION_NONE
              : KVA_MOTION_FULL;
    kva_state_set_motion_mode(state, next);
}

static void simulate_silent_speech(uint64_t *until, kva_speech_plan *plan,
                                   const char *text, int rate)
{
    (void)kva_speech_plan_build(plan, text, rate);
    *until = kva_monotonic_ns() + (uint64_t)plan->duration_ms * UINT64_C(1000000);
}

static bool process_events(kittyts_session *terminal, kva_state *state,
                           kva_speech *speech, char *text, size_t *text_length,
                           size_t *paste_start, bool *paste_active,
                           uint64_t *silent_speech_until, kva_speech_plan *plan,
                           int rate, bool silent,
                           bool *quit)
{
    kittyin_event event;

    if (kittyts_read_input(terminal) < 0 && errno != EAGAIN &&
        errno != EWOULDBLOCK && errno != EINTR)
        return false;
    while (kittyts_next_event(terminal, &event)) {
        if (event.kind == KITTYIN_EVENT_PASTE) {
            const kittyin_paste_event *paste = &event.data.paste;
            if (!*paste_active) {
                *paste_active = true;
                *paste_start = *text_length;
            }
            if (!append_paste(text, text_length, paste->bytes, paste->length)) {
                *text_length = *paste_start;
                text[*text_length] = '\0';
            }
            if (paste->final) {
                if (!kva_utf8_validate(text, *text_length)) {
                    *text_length = *paste_start;
                    text[*text_length] = '\0';
                }
                *paste_active = false;
            }
            continue;
        }
        if (event.kind != KITTYIN_EVENT_KEY) continue;
        {
            const kittykb_event *key = &event.data.key;
            const bool edge = key->action == KITTYKB_ACTION_PRESS;
            const bool typed = edge || key->action == KITTYKB_ACTION_REPEAT;
            const bool control = (key->modifiers & KITTYKB_MOD_CTRL) != 0u;
            const bool alt = (key->modifiers & KITTYKB_MOD_ALT) != 0u;
            unsigned int index;

            if (edge && control && (key_letter(key, 'c') || key_letter(key, 'q'))) {
                *quit = true;
            } else if (edge && key->key == KITTYKB_KEY_ESCAPE) {
                *quit = true;
            } else if (edge && control && key_letter(key, 'x')) {
                kva_speech_stop(speech);
                *silent_speech_until = 0u;
            } else if (edge && control && key_letter(key, 'r')) {
                cycle_motion(state);
            } else if (edge && key->key == KITTYKB_KEY_TAB) {
                kva_state_set_emotion(state, (kva_emotion)(
                    ((unsigned int)state->emotion + 1u) % KVA_EMOTION_COUNT));
            } else if (edge && key->key >= KITTYKB_KEY_F1 &&
                       key->key <= KITTYKB_KEY_F8) {
                kva_state_set_emotion(state, (kva_emotion)(
                    key->key - KITTYKB_KEY_F1));
            } else if (edge && key->key == KITTYKB_KEY_ENTER) {
                if (text_has_content(text)) {
                    if (silent) simulate_silent_speech(silent_speech_until, plan, text, rate);
                    else (void)kva_speech_say(speech, text);
                }
            } else if (typed && key->key == KITTYKB_KEY_BACKSPACE) {
                (void)kva_utf8_backspace(text, text_length);
            } else if (typed && !control && !alt) {
                if (key->text_length > 0u) {
                    for (index = 0u; index < key->text_length; ++index) {
                        const uint32_t codepoint = key->text[index];
                        if (codepoint >= 0x20u && codepoint != 0x7fu)
                            (void)kva_utf8_append(text, KVA_TEXT_CAPACITY + 1u,
                                                  text_length, codepoint);
                    }
                } else if (key->key >= 0x20u && key->key <= 0x10ffffu) {
                    (void)kva_utf8_append(text, KVA_TEXT_CAPACITY + 1u,
                                          text_length, key->key);
                }
            }
        }
    }
    return true;
}

static void sleep_until(uint64_t deadline_ns)
{
    struct timespec deadline;
    int result;

    deadline.tv_sec = (time_t)(deadline_ns / UINT64_C(1000000000));
    deadline.tv_nsec = (long)(deadline_ns % UINT64_C(1000000000));
    do {
        result = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME,
                                 &deadline, NULL);
    } while (result == EINTR && !app_stop_requested);
}

int kva_headless_run(const kva_app_config *config, const char *argv0)
{
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_state state;
    kva_speech_snapshot speech = {0};
    kva_speech_plan plan = {0};
    char root[KVA_PATH_CAPACITY];
    char error[KVA_STATUS_CAPACITY];
    uint64_t steps;
    uint64_t index;
    int result = EXIT_FAILURE;

    if (!kva_art_find_root(config->asset_root, argv0, root, sizeof root)) {
        (void)fputs("kilix-avatar: cannot find the Kilix runtime art pack\n",
                    stderr);
        return EXIT_FAILURE;
    }
    if (!kva_art_pack_load(&pack, root, error, sizeof error)) {
        (void)fprintf(stderr, "kilix-avatar: %s\n", error);
        return EXIT_FAILURE;
    }
    if (!kva_render_context_resize(&render, config->headless_width,
                                   config->headless_height)) {
        (void)fputs("kilix-avatar: cannot allocate the headless frame\n", stderr);
        goto done;
    }
    kva_state_init(&state, config->seed, config->motion_mode);
    state.emotion = config->emotion;
    state.previous_emotion = config->emotion;
    state.pose_emotion = config->emotion;
    state.emotion_mix = 1.0f;
    kva_state_set_speaking(&state, config->initial_speaking);
    (void)kva_speech_plan_build(&plan, config->initial_text, config->rate);
    steps = (uint64_t)(config->headless_time * (double)KVA_SIMULATION_HZ);
    for (index = 0u; index < steps; ++index) {
        kva_state_follow_speech(&state, &plan, index * 1000u / KVA_SIMULATION_HZ,
                                config->initial_speaking);
        kva_state_step(&state);
    }
    speech.speaking = config->initial_speaking;
    speech.coarse_sync = true;
    (void)snprintf(speech.status, sizeof speech.status,
                   "deterministic headless frame");
    if (!kva_render_frame(&render, &pack, &state,
                          config->initial_text != NULL ? config->initial_text : "",
                          &speech, false) ||
        !sr_write_ppm(&render.frame, config->headless_output)) {
        (void)fprintf(stderr, "kilix-avatar: cannot write %s: %s\n",
                      config->headless_output, strerror(errno));
        goto done;
    }
    result = EXIT_SUCCESS;
done:
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
    return result;
}

int kva_app_run(const kva_app_config *config, const char *argv0)
{
    static const char demo_phrase[] =
        "Hello! I am Kilix, your animated fire kitten.";
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_speech speech = {0};
    kva_speech_snapshot snapshot = {0};
    kva_speech_plan plan = {0};
    uint64_t speech_id = 0u;
    kva_state state;
    kittyts_session terminal;
    kittyts_options options;
    signal_scope signals = {0};
    char root[KVA_PATH_CAPACITY];
    char error[KVA_STATUS_CAPACITY];
    char text[KVA_TEXT_CAPACITY + 1u];
    size_t text_length = 0u;
    size_t paste_start = 0u;
    bool paste_active = false;
    bool terminal_started = false;
    bool speech_initialized = false;
    bool quit = false;
    bool failed = false;
    uint64_t silent_speech_until = 0u;
    uint64_t last_time;
    uint64_t accumulator = 0u;
    uint64_t next_present;
    uint64_t started;
    const uint64_t step_ns = UINT64_C(1000000000) / KVA_SIMULATION_HZ;
    int width;
    int height;

    if (!isatty(config->terminal_fd) || !isatty(STDOUT_FILENO)) {
        (void)fputs("kilix-avatar: interactive mode needs a terminal; "
                    "use --headless-frame for offline rendering\n", stderr);
        return EXIT_FAILURE;
    }
    if (!copy_initial_text(text, &text_length,
                           config->initial_text != NULL
                               ? config->initial_text
                               : (config->demo ? demo_phrase : ""))) {
        (void)fputs("kilix-avatar: initial text is invalid or too long\n", stderr);
        return EXIT_FAILURE;
    }
    if (!kva_art_find_root(config->asset_root, argv0, root, sizeof root)) {
        (void)fputs("kilix-avatar: cannot find assets; set KILIX_AVATAR_ASSETS\n",
                    stderr);
        return EXIT_FAILURE;
    }
    if (!kva_art_pack_load(&pack, root, error, sizeof error)) {
        (void)fprintf(stderr, "kilix-avatar: %s\n", error);
        return EXIT_FAILURE;
    }
    if (!kva_speech_init(&speech, config->provider, config->voice,
                         config->rate, config->silent, error, sizeof error)) {
        (void)fprintf(stderr, "kilix-avatar: %s\n", error);
        kva_art_pack_clear(&pack);
        return EXIT_FAILURE;
    }
    speech_initialized = true;
    kittyts_session_init(&terminal);
    kittyts_options_init(&options);
    options.framebuffer.min_width = APP_MIN_WIDTH;
    options.framebuffer.min_height = APP_MIN_HEIGHT;
    options.framebuffer.max_width = APP_MAX_WIDTH;
    options.framebuffer.max_height = APP_MAX_HEIGHT;
    options.keyboard.flags = KITTYKB_FLAGS_DEFAULT;
    options.bracketed_paste = true;
    options.focus_events = true;
    if (kittyts_start(&terminal, config->terminal_fd, STDOUT_FILENO, &options) != 0) {
        (void)fprintf(stderr, "kilix-avatar: terminal graphics unavailable: %s\n",
                      strerror(errno));
        failed = true;
        goto done;
    }
    terminal_started = true;
    if (!signals_install(&signals, &terminal)) {
        (void)fprintf(stderr, "kilix-avatar: signal setup failed: %s\n",
                      strerror(errno));
        failed = true;
        goto done;
    }
    width = kittyts_width(&terminal);
    height = kittyts_height(&terminal);
    if (!kva_render_context_resize(&render, width, height)) {
        failed = true;
        goto done;
    }
    kva_state_init(&state, config->seed, config->motion_mode);
    kva_state_set_emotion(&state, config->emotion);
    if (text_has_content(text) && (config->initial_text != NULL || config->demo)) {
        if (config->silent) simulate_silent_speech(&silent_speech_until, &plan, text, config->rate);
        else (void)kva_speech_say(&speech, text);
    }
    started = kva_monotonic_ns();
    last_time = started;
    next_present = started;
    while (!quit && !app_stop_requested) {
        uint64_t now = kva_monotonic_ns();
        uint64_t elapsed = now >= last_time ? now - last_time : 0u;
        unsigned int catchup = 0u;
        int resized_width;
        int resized_height;

        last_time = now;
        if (elapsed > step_ns * APP_MAX_CATCHUP_STEPS)
            elapsed = step_ns * APP_MAX_CATCHUP_STEPS;
        accumulator += elapsed;
        if (!process_events(&terminal, &state, &speech, text, &text_length,
                            &paste_start, &paste_active, &silent_speech_until,
                            &plan, config->rate, config->silent, &quit)) {
            failed = true;
            break;
        }
        kva_speech_snapshot_read(&speech, &snapshot);
        if (config->silent) {
            snapshot.speaking = silent_speech_until > now;
            snapshot.daemon_available = false;
            (void)snprintf(snapshot.status, sizeof snapshot.status,
                           snapshot.speaking ? "silent animation preview"
                                             : "silent mode");
        }
        uint64_t speech_elapsed = 0u;
        if (config->silent) {
            const uint64_t speech_start = silent_speech_until > (uint64_t)plan.duration_ms * UINT64_C(1000000)
                ? silent_speech_until - (uint64_t)plan.duration_ms * UINT64_C(1000000) : now;
            if (now >= speech_start) speech_elapsed = (now - speech_start) / UINT64_C(1000000);
        } else {
            if (snapshot.utterance_id != speech_id) {
                speech_id = snapshot.utterance_id;
                (void)kva_speech_plan_build(&plan, snapshot.text, config->rate);
            }
            if (snapshot.playback_started_ns != 0u && now >= snapshot.playback_started_ns)
                speech_elapsed = (now - snapshot.playback_started_ns) / UINT64_C(1000000);
        }
        kva_state_follow_speech(&state, &plan, speech_elapsed, snapshot.speaking);
        while (accumulator >= step_ns && catchup < APP_MAX_CATCHUP_STEPS) {
            kva_state_step(&state);
            accumulator -= step_ns;
            ++catchup;
            if (config->demo && state.tick > 0u && state.tick % 210u == 0u)
                kva_state_set_emotion(&state, (kva_emotion)(
                    ((unsigned int)state.emotion + 1u) % KVA_EMOTION_COUNT));
        }
        if (kittyts_check_resize(&terminal, &resized_width, &resized_height)) {
            if (!kva_render_context_resize(&render, resized_width,
                                           resized_height)) {
                failed = true;
                break;
            }
            width = resized_width;
            height = resized_height;
        }
        if (now >= next_present) {
            if (!kva_render_frame(&render, &pack, &state, text, &snapshot, true) ||
                !kittyts_present(&terminal, render.rgba, width, height)) {
                failed = true;
                break;
            }
            do next_present += step_ns; while (next_present <= now);
        }
        if (kittyts_failed(&terminal)) {
            failed = true;
            break;
        }
        if (config->duration > 0.0 &&
            (double)(now - started) / 1000000000.0 >= config->duration)
            break;
        now = kva_monotonic_ns();
        if (next_present > now) sleep_until(next_present);
    }
done:
    signals_restore(&signals);
    if (terminal_started) kittyts_stop(&terminal);
    if (speech_initialized) kva_speech_destroy(&speech, true);
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
    return failed ? EXIT_FAILURE : EXIT_SUCCESS;
}

static bool chat_events(kittyts_session *terminal, kva_chat *chat,
                         kva_state *state, bool *quit)
{
    kittyin_event event;
    if (kittyts_read_input(terminal) < 0 && errno != EAGAIN &&
        errno != EWOULDBLOCK && errno != EINTR) return false;
    while (kittyts_next_event(terminal, &event)) {
        if (event.kind == KITTYIN_EVENT_FOCUS) {
            if (!event.data.focus.focused && chat->volume_dragging) {
                kva_chat_set_volume(chat, chat->volume, true);
                chat->volume_dragging = false;
            }
            kva_chat_mic_focus(chat, event.data.focus.focused);
            continue;
        }
        if (event.kind == KITTYIN_EVENT_KEY && event.data.key.action == KITTYKB_ACTION_RELEASE)
            kva_chat_key(chat, &event.data.key);
        if (kittyts_width(terminal) < KVA_CHAT_MIN_WIDTH ||
            kittyts_height(terminal) < KVA_CHAT_MIN_HEIGHT) {
            kva_chat_mic_focus(chat, false);
            chat->paste_length = 0u;
            chat->paste_overflow = false;
            if (event.kind == KITTYIN_EVENT_KEY && event.data.key.action == KITTYKB_ACTION_PRESS) {
                const kittykb_event *key = &event.data.key;
                const bool ctrl = (key->modifiers & KITTYKB_MOD_CTRL) != 0u;
                if (ctrl && (key_letter(key, 'q') || key_letter(key, 'c'))) *quit = true;
                else if (key->key == KITTYKB_KEY_ESCAPE || (ctrl && key_letter(key, 'x')))
                    kva_chat_cancel(chat);
            }
            continue;
        }
        if (event.kind == KITTYIN_EVENT_PASTE) kva_chat_paste(chat, &event.data.paste);

        else if (event.kind == KITTYIN_EVENT_MOUSE) {
            const kittyin_mouse_event *mouse = &event.data.mouse;
            int x = mouse->x;
            int y = mouse->y;
            if (!mouse->pixel_coordinates) {
                x *= kittyts_cell_width(terminal);
                y *= kittyts_cell_height(terminal);
            }
            x -= kittyts_origin_x(terminal);
            y -= kittyts_origin_y(terminal);
            if (kva_chat_volume_mouse(chat, kittyts_width(terminal), kittyts_height(terminal), x, y, mouse)) continue;
            if (mouse->action == KITTYIN_MOUSE_WHEEL) {
                if (chat->codex_menu) chat->codex_offset -= (int)mouse->wheel_y;
                else chat->scroll -= (int)mouse->wheel_y * 81;
                if (chat->scroll < 0) chat->scroll = 0;
                if (chat->scroll > chat->max_scroll) chat->scroll = chat->max_scroll;
            } else if (mouse->action == KITTYIN_MOUSE_PRESS && mouse->button == 1u)
                kva_chat_click(chat, kittyts_width(terminal), kittyts_height(terminal), x, y);
        } else if (event.kind == KITTYIN_EVENT_KEY) {
            const kittykb_event *key = &event.data.key;
            const bool press = key->action == KITTYKB_ACTION_PRESS;
            const bool ctrl = (key->modifiers & KITTYKB_MOD_CTRL) != 0u;
            if (press && ctrl && (key_letter(key, 'q') || key_letter(key, 'c'))) *quit = true;
            else if (press && ctrl && key_letter(key, 'r')) cycle_motion(state);
            else kva_chat_key(chat, key);
        }
    }
    return true;
}

int kva_chat_run(const kva_app_config *config, const char *argv0)
{
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_state state;
    kittyts_session terminal;
    kittyts_options options;
    signal_scope signals = {0};
    kva_chat *chat = calloc(1u, sizeof *chat);
    char root[KVA_PATH_CAPACITY];
    char error[KVA_STATUS_CAPACITY];
    bool terminal_started = false;
    bool quit = false;
    bool pending_initial = config->initial_text != NULL;
    bool failed = true;
    uint64_t last_time, next_present, started, accumulator = 0u;
    const uint64_t step = UINT64_C(1000000000) / KVA_SIMULATION_HZ;
    int width = config->headless_width;
    int height = config->headless_height;
    if (chat == NULL) return EXIT_FAILURE;
    chat->fd = -1;
    chat->child = -1;
    chat->focused = true;
    chat->persistent = config->conversation != NULL;
    chat->volume = 100;
    chat->volume_ready = config->headless_output != NULL;
    kittyts_session_init(&terminal);
    if (!kva_text_init()) {
        (void)fputs("kilix-avatar: cannot load a font through fontconfig/FreeType\n", stderr);
        goto done;
    }
    if (!kva_art_find_root(config->asset_root, argv0, root, sizeof root)) {
        (void)fputs("kilix-avatar: cannot find assets; set KILIX_AVATAR_ASSETS\n", stderr);
        goto done;
    }
    if (!kva_art_pack_load(&pack, root, error, sizeof error)) {
        (void)fprintf(stderr, "kilix-avatar: %s\n", error);
        goto done;
    }
    kva_state_init(&state, config->seed, config->motion_mode);
    kva_state_set_emotion(&state, config->emotion);
    if (config->headless_output == NULL) {
        if (!isatty(config->terminal_fd) || !isatty(STDOUT_FILENO)) {
            (void)fputs("kilix-avatar: chat needs a graphical terminal\n", stderr);
            goto done;
        }
        kittyts_options_init(&options);
        /* Never force graphics larger than the usable cell grid: that scrolls
         * the placement and invalidates mouse coordinates. Small viewports get
         * a resize notice until the full chat interface fits again. */
        options.framebuffer.min_width = 1;
        options.framebuffer.min_height = 1;
        options.framebuffer.max_width = 1600;
        options.framebuffer.max_height = 1000;
        options.keyboard.flags = KITTYKB_FLAGS_DEFAULT;
        options.bracketed_paste = true;
        options.focus_events = true;
        options.mouse_tracking = KITTYIN_MOUSE_TRACKING_BUTTON;
        if (kittyts_start(&terminal, config->terminal_fd, STDOUT_FILENO, &options) != 0) {
            (void)fprintf(stderr, "kilix-avatar: terminal graphics unavailable: %s\n", strerror(errno));
            goto done;
        }
        terminal_started = true;
        if (!kva_chat_start(chat, config, argv0)) {
            (void)fprintf(stderr, "kilix-avatar: %s\n", chat->status);
            goto done;
        }
        if (!signals_install(&signals, &terminal)) goto done;
        width = kittyts_width(&terminal);
        height = kittyts_height(&terminal);
    } else {
        if (width < KVA_CHAT_MIN_WIDTH || height < KVA_CHAT_MIN_HEIGHT) {
            (void)fputs("kilix-avatar: a chat frame must be at least 480 by 420\n", stderr);
            goto done;
        }
        (void)snprintf(chat->status, sizeof chat->status, "Offline interface preview · no model connected");
        (void)snprintf(chat->model, sizeof chat->model, "%s", config->model != NULL ? config->model : "Offline preview");
    }
    if (config->initial_text != NULL && !kva_chat_insert(chat, config->initial_text, strlen(config->initial_text))) {
        (void)fputs("kilix-avatar: initial text must be at most 4096 UTF-8 bytes\n", stderr);
        goto done;
    }
    if (!kva_render_context_resize(&render, width, height)) goto done;
    if (config->headless_output != NULL) {
        uint64_t tick;
        const uint64_t ticks = (uint64_t)(config->headless_time * (double)KVA_SIMULATION_HZ);
        for (tick = 0u; tick < ticks; ++tick) kva_state_step(&state);
        failed = !kva_chat_render(&render, &pack, &state, chat) ||
                  !sr_write_ppm(&render.frame, config->headless_output);
        goto done;
    }
    started = last_time = next_present = kva_monotonic_ns();
    failed = false;
    while (!quit && !app_stop_requested) {
        const uint64_t now = kva_monotonic_ns();
        uint64_t elapsed = now >= last_time ? now - last_time : 0u;
        int resized_width, resized_height;
        if (elapsed > step * 5u) elapsed = step * 5u;
        accumulator += elapsed;
        last_time = now;
        if (!chat_events(&terminal, chat, &state, &quit)) { failed = true; break; }
        kva_chat_poll(chat);
        const uint64_t speech_elapsed = now >= chat->animation_started_ns
            ? (now - chat->animation_started_ns) / UINT64_C(1000000) : 0u;
        kva_state_follow_speech(&state, &chat->animation, speech_elapsed,
            chat->voice_speaking && chat->animation.count > 0u);
        if (pending_initial && chat->ready && kva_chat_submit(chat)) pending_initial = false;
        kva_state_set_emotion(&state, chat->busy && !chat->voice_speaking
                                      ? KVA_EMOTION_THOUGHTFUL : config->emotion);
        while (accumulator >= step) {
            kva_state_step(&state);
            accumulator -= step;
        }
        if (kittyts_check_resize(&terminal, &resized_width, &resized_height)) {
            if (!kva_render_context_resize(&render, resized_width, resized_height)) { failed = true; break; }
            width = resized_width;
            height = resized_height;
        }
        if (now >= next_present) {
            if (!kva_chat_render(&render, &pack, &state, chat) ||
                !kittyts_present(&terminal, render.rgba, width, height)) { failed = true; break; }
            do next_present += step; while (next_present <= now);
        }
        if (kittyts_failed(&terminal)) { failed = true; break; }
        if (config->duration > 0.0 && (double)(now - started) / 1000000000.0 >= config->duration) break;
        if (next_present > kva_monotonic_ns()) sleep_until(next_present);
    }
done:
    signals_restore(&signals);
    if (terminal_started) kittyts_stop(&terminal);
    kva_chat_close(chat);
    free(chat);
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
    kva_text_close();
    return failed ? EXIT_FAILURE : EXIT_SUCCESS;
}
