#include "../src/chat.h"

#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void key(kva_chat *chat, uint32_t code, uint32_t modifiers)
{
    const kittykb_event event = { .key = code, .action = KITTYKB_ACTION_PRESS,
                                  .modifiers = modifiers };
    kva_chat_key(chat, &event);
}

static void emit(int fd, uint32_t kind, uint32_t turn, const char *text)
{
    unsigned char packet[32784];
    uint32_t value;
    const size_t length = strlen(text);
    (void)memcpy(packet, "KVA1", 4u);
    value = htonl(kind); (void)memcpy(packet + 4u, &value, 4u);
    value = htonl(turn); (void)memcpy(packet + 8u, &value, 4u);
    value = htonl((uint32_t)length); (void)memcpy(packet + 12u, &value, 4u);
    (void)memcpy(packet + 16u, text, length);
    assert(send(fd, packet, length + 16u, 0) == (ssize_t)(length + 16u));
}

static void test_editing(kva_chat *chat)
{
    kittyin_paste_event paste = { .final = true };
    assert(kva_chat_insert(chat, "café", 5u));
    key(chat, KITTYKB_KEY_LEFT, 0u);
    assert(chat->cursor == 3u);
    key(chat, KITTYKB_KEY_DELETE, 0u);
    assert(strcmp(chat->input, "caf") == 0);
    key(chat, KITTYKB_KEY_HOME, 0u);
    assert(kva_chat_insert(chat, "猫", 3u));
    key(chat, KITTYKB_KEY_BACKSPACE, 0u);
    assert(strcmp(chat->input, "caf") == 0);
    key(chat, KITTYKB_KEY_END, 0u);
    key(chat, KITTYKB_KEY_ENTER, KITTYKB_MOD_SHIFT);
    assert(strcmp(chat->input, "caf\n") == 0);
    key(chat, 'u', KITTYKB_MOD_CTRL);
    assert(chat->input_length == 0u);
    assert(!kva_chat_insert(chat, "a\0b", 3u));
    assert(!kva_chat_insert(chat, "\xff", 1u));
    (void)memcpy(paste.bytes, "hello\nworld", 11u);
    paste.length = 11u;
    kva_chat_paste(chat, &paste);
    assert(strcmp(chat->input, "hello\nworld") == 0);
    assert(chat->count == 0u);  /* Pasting never submits. */
    chat->paste_overflow = true;
    kva_chat_paste(chat, &paste);
    assert(strcmp(chat->input, "hello\nworld") == 0);
    key(chat, 'u', KITTYKB_MOD_CTRL);
    key(chat, KITTYKB_KEY_F1, 0u);
    assert(chat->input_length == 0u);
}

static void test_protocol(kva_chat *chat)
{
    int pair[2];
    unsigned char command[8192];
    assert(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair) == 0);
    chat->fd = pair[0];
    emit(pair[1], 101u, 0u, "test:local");
    kva_chat_poll(chat);
    assert(chat->ready);
    assert(kva_chat_insert(chat, "hello", 5u));
    assert(kva_chat_submit(chat));
    assert(recv(pair[1], command, sizeof command, 0) == 21);
    emit(pair[1], 103u, 0u, "stale");
    emit(pair[1], 103u, 1u, "Hello!");
    kva_chat_poll(chat);
    assert(strcmp(chat->messages[1].text, "Hello!") == 0);
    kva_chat_cancel(chat);
    assert(chat->messages[1].interrupted && !chat->busy);
    emit(pair[1], 103u, 1u, "must not arrive");
    emit(pair[1], 106u, 2u, "partial");
    kva_chat_poll(chat);
    assert(strcmp(chat->messages[1].text, "Hello!") == 0);
    kva_chat_reset(chat);
    assert(chat->confirm_reset && chat->count == 2u);
    kva_chat_reset(chat);
    assert(chat->count == 2u && chat->control_pending == KVA_CHAT_CONTROL_RESET);
    emit(pair[1], 105u, 3u, "Could not clear conversation. History was kept.");
    kva_chat_poll(chat);
    assert(chat->count == 2u && chat->ready && chat->error);
    assert(chat->control_pending == KVA_CHAT_CONTROL_NONE);
    kva_chat_reset(chat);
    kva_chat_reset(chat);
    assert(chat->count == 2u);
    emit(pair[1], 101u, 4u, "test:local");
    kva_chat_poll(chat);
    assert(chat->count == 0u && chat->last_prompt[0] == '\0');

    assert(kva_chat_insert(chat, "second", 6u));
    assert(kva_chat_submit(chat));
    emit(pair[1], 103u, 5u, "par");
    kva_chat_poll(chat);
    /* These packets are queued when the UI processes Stop first. */
    emit(pair[1], 103u, 5u, "tial view of a completed answer");
    emit(pair[1], 104u, 5u, "");
    kva_chat_cancel(chat);
    assert(chat->control_pending == KVA_CHAT_CONTROL_CANCEL);
    assert(kva_chat_insert(chat, "blocked until acknowledgement", 29u));
    assert(!kva_chat_submit(chat));
    kva_chat_poll(chat);
    assert(strcmp(chat->messages[1].text, "par") == 0);
    emit(pair[1], 106u, 6u, "completed\npartial view of a completed answer");
    kva_chat_poll(chat);
    assert(strcmp(chat->messages[1].text, "partial view of a completed answer") == 0);
    assert(!chat->messages[1].interrupted);
    assert(chat->control_pending == KVA_CHAT_CONTROL_NONE);
    kva_chat_refresh(chat);
    assert(!chat->busy && chat->control_pending == KVA_CHAT_CONTROL_REFRESH);
    emit(pair[1], 105u, 7u, "Discovery unavailable");
    kva_chat_poll(chat);
    assert(!chat->messages[1].interrupted && !chat->ready);
    kva_chat_refresh(chat);
    kva_chat_cancel(chat);
    emit(pair[1], 106u, 9u, "partial");
    kva_chat_poll(chat);
    assert(!chat->messages[1].interrupted);
    assert(strcmp(chat->status, "Connection stopped. Press Retry to reconnect.") == 0);
    (void)close(pair[1]);
    kva_chat_poll(chat);
    assert(chat->fd == -1 && !chat->ready);
    chat->count = 0u;
}

static void test_text(void)
{
    int x = -1, y = -1;
    sr_canvas emoji = {0};
    size_t painted = 0u, pixel;
    assert(kva_text_init());
    assert(kva_text_width("hello", 5u, 18) > 0);
    assert(sr_canvas_init(&emoji, 80, 40));
    assert(kva_text_draw(&emoji, 2, 2, "🌿🔥", strlen("🌿🔥"), 18, 0xffffffu) > 0);
    for (pixel = 0u; pixel < (size_t)emoji.w * (size_t)emoji.h; ++pixel)
        if (emoji.px[pixel] != 0u) ++painted;
    assert(painted > 0u);  /* Color glyphs or a visible fallback, never silence. */
    assert(kva_text_width("🌿\ufe0f", strlen("🌿\ufe0f"), 18) ==
           kva_text_width("🌿", strlen("🌿"), 18));
    sr_canvas_free(&emoji);
    assert(kva_text_wrap(NULL, 10, 20, 500, "line\n", 18, 0u, 5, &x, &y) == 54);
    assert(x == 10 && y == 47);
    assert(kva_text_wrap(NULL, 0, 0, 20, "long text wraps", 18, 0u, -1, NULL, NULL) > 54);
    {
        const char *samples[] = { "", "aaaa\nx\naaaa\n", "one two three four",
                                  "abcdefghij", "猫é猫\n猫é\n猫é猫", "first\n\nlast" };
        size_t sample;
        int width;
        for (sample = 0u; sample < sizeof samples / sizeof samples[0]; ++sample) {
            const char *text = samples[sample];
            for (width = 18; width <= 500; width += 241) {
                size_t cursor;
                for (cursor = 0u; cursor <= strlen(text); ++cursor) {
                    if (((unsigned char)text[cursor] & 0xc0u) == 0x80u) continue;
                    (void)kva_text_wrap(NULL, 0, 0, width, text, 18, 0u,
                                        (int)cursor, &x, &y);
                    assert(kva_text_hit_test(text, width, 18, x, y) == cursor);
                }
                assert(kva_text_hit_test(text, width, 18, -100, -100) == 0u);
                assert(kva_text_hit_test(text, width, 18, 10000, 10000) == strlen(text));
            }
        }
    }
    kva_text_close();
}

static void test_vertical_editing(void)
{
    kva_chat *chat = calloc(1u, sizeof *chat);
    assert(chat != NULL);
    chat->fd = -1;
    chat->child = -1;
    assert(kva_text_init());
    chat->composer_width = 500;
    key(chat, 'u', KITTYKB_MOD_CTRL);
    assert(kva_chat_insert(chat, "aaaa\nx\naaaa\n", 12u));
    chat->cursor = 4u;
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 6u);
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 11u);
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 12u);
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 12u);
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 11u);
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 6u);
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 4u);
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 4u);
    key(chat, KITTYKB_KEY_LEFT, 0u);
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 6u);
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 10u);
    chat->composer_scroll = 27;
    kva_chat_click(chat, 640, 480, 40, 354);
    assert(chat->cursor == 5u && !chat->vertical_move && chat->focused);
    assert(kva_chat_insert(chat, "é", 2u));
    assert(strcmp(chat->input, "aaaa\néx\naaaa\n") == 0);
    key(chat, 'u', KITTYKB_MOD_CTRL);
    assert(kva_chat_insert(chat, "猫é猫\n猫é\n猫é猫", 23u));
    chat->cursor = 8u;
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 14u);
    key(chat, KITTYKB_KEY_DOWN, 0u); assert(chat->cursor == 23u);
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 14u);
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 8u);
    key(chat, 'u', KITTYKB_MOD_CTRL);
    assert(kva_chat_insert(chat, "abcdefghij", 10u));
    chat->composer_width = 30;
    chat->cursor = 0u;
    key(chat, KITTYKB_KEY_DOWN, 0u);
    {
        int x = -1, y = -1;
        (void)kva_text_wrap(NULL, 0, 0, 30, chat->input, 18, 0u,
                            (int)chat->cursor, &x, &y);
        assert(x == 0 && y == 27);
    }
    key(chat, KITTYKB_KEY_UP, 0u); assert(chat->cursor == 0u);
    key(chat, 'u', KITTYKB_MOD_CTRL);
    chat->composer_scroll = 0;
    kva_text_close();
    free(chat);
}

static void face_coverage_check(void)
{
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_state state;
    assert(sr_canvas_init(&pack.emotions[0].canvas, 1024, 1024));
    sr_clear(&pack.emotions[0].canvas, 0xa02010u);
    pack.loaded = true;
    kva_state_init(&state, 42u, KVA_MOTION_NONE);
    /* A fully opaque test plate must cover every scanline across the three
     * cache bands, including fractional pixel boundaries at small sizes. */
    const int sizes[][2] = {{216, 238}, {480, 540}, {640, 480}};
    for (size_t i = 0u; i < sizeof sizes / sizeof sizes[0]; ++i) {
        assert(kva_render_context_resize(&render, sizes[i][0], sizes[i][1]));
        assert(kva_render_portrait(&render, &pack, &state));
        for (int y = 22; y < 22 + render.sprite_size && y < render.frame.h; ++y) {
            const uint32_t pixel = render.frame.px[(size_t)y * (size_t)render.frame.w + (size_t)render.frame.w / 2u];
            if (pixel != 0xffa02010u) (void)fprintf(stderr, "face band gap at %dx%d y=%d: %08x\n", render.frame.w, render.frame.h, y, pixel);
            assert(pixel == 0xffa02010u);
        }
    }
    /* Two conspicuous irises disappear completely at lid closure. */
    for (int y = 615; y < 655; ++y) for (int x = 370; x < 414; ++x) {
        sr_px(&pack.emotions[0].canvas, x, y, 0x00ff00u);
        sr_px(&pack.emotions[0].canvas, 1024 - x, y, 0x00ff00u);
    }
    assert(kva_render_context_resize(&render, 640, 600));
    state.motion_mode = KVA_MOTION_REDUCED;
    for (unsigned int closed = 0u; closed < 2u; ++closed) {
        state.blink_amount = (float)closed;
        assert(kva_render_portrait(&render, &pack, &state));
        size_t iris_pixels = 0u;
        for (int y = 0; y < render.frame.h; ++y) for (int x = 0; x < render.frame.w; ++x) {
            const uint32_t pixel = render.frame.px[(size_t)y * (size_t)render.frame.w + (size_t)x];
            if (((pixel >> 8) & 255u) > 180u && ((pixel >> 16) & 255u) < 50u) ++iris_pixels;
        }
        if (closed && iris_pixels != 0u) (void)fprintf(stderr, "closed lid left %zu iris pixels\n", iris_pixels);
        assert(closed ? iris_pixels == 0u : iris_pixels > 100u);
    }
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
}

static void render_check(kva_chat *chat, const char *argv0, const char *output)
{
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_state state;
    char root[KVA_PATH_CAPACITY], error[KVA_STATUS_CAPACITY];
    uint64_t started;
    unsigned int frame;
    face_coverage_check();
    assert(kva_text_init());
    assert(kva_art_find_root(NULL, argv0, root, sizeof root));
    assert(kva_art_pack_load(&pack, root, error, sizeof error));
    {
        kva_render_context cached = {0};
        kva_state still;
        kva_state_init(&still, 42u, KVA_MOTION_NONE);
        assert(kva_render_context_resize(&cached, 640, 480));
        for (unsigned int mood = 0u; mood < KVA_EMOTION_COUNT; ++mood) {
            still.emotion = still.previous_emotion = still.pose_emotion = (kva_emotion)mood;
            for (unsigned int mouth = 0u; mouth < KVA_VISEME_COUNT; ++mouth) {
                still.viseme = still.previous_viseme = (kva_viseme)mouth;
                still.mouth_amount = 1.0f;
                assert(kva_render_portrait(&cached, &pack, &still));
            }
        }
        const uint64_t builds = cached.sprite_builds;
        const uint64_t face_builds = cached.face_builds;
        for (unsigned int frame_index = 0u; frame_index < 10u; ++frame_index)
            assert(kva_render_portrait(&cached, &pack, &still));
        assert(cached.sprite_builds == builds && builds == 15u);
        assert(cached.face_builds == face_builds);
        assert(cached.sprite_bytes <= 16u * 1024u * 1024u);
        /* A viseme must never paint over the emotion's eyes or brows. */
        uint32_t *eyes = malloc(200u * 640u * sizeof *eyes);
        assert(eyes != NULL);
        (void)memcpy(eyes, cached.frame.px + 200u * 640u, 200u * 640u * sizeof *eyes);
        still.mouth_amount = 0.0f;
        assert(kva_render_portrait(&cached, &pack, &still));
        /* At 640px width the mouth's first row is y=360. */
        assert(memcmp(eyes, cached.frame.px + 200u * 640u, 145u * 640u * sizeof *eyes) == 0);
        free(eyes);
        /* A blink invalidates only the eye band; head placement and the
         * phonetic mouth remain independent of that cached geometry. */
        still.motion_mode = KVA_MOTION_REDUCED;
        still.blink_amount = 0.5f;
        assert(kva_render_portrait(&cached, &pack, &still));
        assert(cached.face_builds == face_builds + 1u);
        assert(kva_render_context_resize(&cached, 216, 238));
        assert(cached.sprite_bytes == 0u);
        assert(kva_render_portrait(&cached, &pack, &still));
        assert(cached.sprite_builds > builds);
        kva_render_context_clear(&cached);
    }
    assert(kva_render_context_resize(&render, 960, 720));
    kva_state_init(&state, 42u, KVA_MOTION_FULL);
    chat->focused = true;
    if (chat->count == 0u) {
        chat->count = 2u;
        chat->messages[0] = (kva_chat_message){0};
        chat->messages[1] = (kva_chat_message){0};
        chat->error = false;
        chat->ready = true;
        chat->messages[0].user = true;
        (void)snprintf(chat->messages[0].text, sizeof chat->messages[0].text,
            "How should I approach learning something new?");
        (void)snprintf(chat->messages[1].text, sizeof chat->messages[1].text,
            "Start with something small enough to finish today.\n\n"
            "1. Pick one concrete thing you want to understand.\n"
            "2. Try it yourself, even if the first attempt is rough.\n"
            "3. Explain what happened in your own words.\n\n"
            "A little practice beats a perfect plan. What would you like to learn?\n"
            "Unicode check: café · 猫 · Καλημέρα.");
        (void)snprintf(chat->model, sizeof chat->model, "test fixture · not a live reply");
        (void)snprintf(chat->status, sizeof chat->status, "Synthetic UI fixture");
    }
    started = kva_monotonic_ns();
    for (frame = 0u; frame < 60u; ++frame) {
        kva_state_step(&state);
        assert(kva_chat_render(&render, &pack, &state, chat));
    }
    (void)printf("60 conversation frames: %.2f ms/frame (render only)\n",
        (double)(kva_monotonic_ns() - started) / 60000000.0);
    if (output != NULL) assert(sr_write_ppm(&render.frame, output));
    assert(kva_render_context_resize(&render, 640, 480));
    assert(kva_chat_render(&render, &pack, &state, chat));
    chat->scroll = 100000;
    assert(kva_chat_render(&render, &pack, &state, chat));
    assert(chat->scroll <= chat->max_scroll);
    /* Maximum newline-heavy history must not overflow scrollbar arithmetic. */
    chat->count = KVA_CHAT_MESSAGES;
    for (frame = 0u; frame < KVA_CHAT_MESSAGES; ++frame) {
        chat->messages[frame] = (kva_chat_message){0};
        (void)memset(chat->messages[frame].text, '\n', KVA_CHAT_ANSWER);
        chat->messages[frame].text[KVA_CHAT_ANSWER] = '\0';
    }
    chat->scroll = 14000000;
    assert(kva_chat_render(&render, &pack, &state, chat));
    /* Tiny viewports show a bounded resize notice, not clipped live controls. */
    const int small_sizes[][2] = {{1, 1}, {320, 200}, {479, 420}, {480, 419}};
    for (size_t small = 0u; small < sizeof small_sizes / sizeof small_sizes[0]; ++small) {
        assert(kva_render_context_resize(&render, small_sizes[small][0], small_sizes[small][1]));
        assert(kva_chat_render(&render, &pack, &state, chat));
        kva_chat_click(chat, small_sizes[small][0], small_sizes[small][1], 400, 45);
        assert(chat->count == KVA_CHAT_MESSAGES);
    }
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
    kva_text_close();
}

static uint64_t render_cpu_ns(void)
{
    struct timespec value;
    assert(clock_gettime(CLOCK_THREAD_CPUTIME_ID, &value) == 0);
    return (uint64_t)value.tv_sec * UINT64_C(1000000000) + (uint64_t)value.tv_nsec;
}

static int compare_timings(const void *left, const void *right)
{
    const double a = *(const double *)left, b = *(const double *)right;
    return (a > b) - (a < b);
}

static bool benchmark_number(const char *text, int low, int high, int *out)
{
    char *end;
    long value;
    errno = 0;
    value = strtol(text, &end, 10);
    if (errno != 0 || end == text || *end != '\0' || value < low || value > high) return false;
    *out = (int)value;
    return true;
}

static int render_benchmark(kva_chat *chat, int argc, char **argv)
{
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_state state;
    struct rusage usage;
    char root[KVA_PATH_CAPACITY], error[KVA_STATUS_CAPACITY];
    double *wall, *cpu;
    unsigned int frame, count;
    int width, height, frames;
    uint64_t started;
    double startup_ms;
    const char *workload;
    if (argc != 6) return 2;
    workload = argv[5];
    if (!benchmark_number(argv[2], 480, 1600, &width) ||
        !benchmark_number(argv[3], 420, 1000, &height) ||
        !benchmark_number(argv[4], 100, 10000, &frames) ||
        (strcmp(workload, "empty") != 0 && strcmp(workload, "conversation") != 0 &&
         strcmp(workload, "maximum") != 0 && strcmp(workload, "editor") != 0)) return 2;
    count = (unsigned int)frames;
    wall = calloc(count, sizeof *wall); cpu = calloc(count, sizeof *cpu);
    assert(wall != NULL && cpu != NULL);
    started = kva_monotonic_ns();
    assert(kva_text_init());
    assert(kva_art_find_root(NULL, argv[0], root, sizeof root));
    assert(kva_art_pack_load(&pack, root, error, sizeof error));
    assert(kva_render_context_resize(&render, width, height));
    kva_state_init(&state, 42u, KVA_MOTION_FULL);
    chat->ready = chat->focused = true;
    (void)snprintf(chat->model, sizeof chat->model, "offline render benchmark");
    (void)snprintf(chat->status, sizeof chat->status, "Synthetic UI; no model or audio");
    if (strcmp(workload, "conversation") == 0 || strcmp(workload, "maximum") == 0) {
        const char *line = "A readable paragraph: café, 猫, and a little practice. ";
        const size_t length = strlen(line);
        const bool maximum = strcmp(workload, "maximum") == 0;
        size_t index;
        chat->count = maximum ? KVA_CHAT_MESSAGES : 6u;
        for (index = 0u; index < chat->count; ++index) {
            size_t offset = 0u;
            kva_chat_message *message = &chat->messages[index];
            message->user = index % 2u == 0u;
            while (offset + length <= (maximum ? KVA_CHAT_ANSWER : 350u)) {
                (void)memcpy(message->text + offset, line, length);
                offset += length;
            }
            message->text[offset] = '\0';
        }
    } else if (strcmp(workload, "editor") == 0) {
        const char *line = "A multiline draft with café and 猫.\n";
        while (chat->input_length + strlen(line) <= KVA_TEXT_CAPACITY)
            assert(kva_chat_insert(chat, line, strlen(line)));
    }
    startup_ms = (double)(kva_monotonic_ns() - started) / 1000000.0;
    /* Warm glyph/layout caches separately; timing never includes asset load. */
    for (frame = 0u; frame < 30u; ++frame) {
        kva_state_step(&state);
        assert(kva_chat_render(&render, &pack, &state, chat));
    }
    for (frame = 0u; frame < count; ++frame) {
        const uint64_t before_wall = kva_monotonic_ns();
        const uint64_t before_cpu = render_cpu_ns();
        kva_state_step(&state);
        assert(kva_chat_render(&render, &pack, &state, chat));
        cpu[frame] = (double)(render_cpu_ns() - before_cpu) / 1000000.0;
        wall[frame] = (double)(kva_monotonic_ns() - before_wall) / 1000000.0;
    }
    qsort(wall, count, sizeof *wall, compare_timings);
    qsort(cpu, count, sizeof *cpu, compare_timings);
    assert(getrusage(RUSAGE_SELF, &usage) == 0);
    (void)printf("{\"scope\":\"CPU render and RGBA packing; no terminal presentation, model or audio\","
        "\"width\":%d,\"height\":%d,\"frames\":%u,\"workload\":\"%s\","
        "\"startup_ms\":%.3f,\"wall_median_ms\":%.3f,\"wall_p95_ms\":%.3f,"
        "\"wall_p99_ms\":%.3f,\"wall_max_ms\":%.3f,\"cpu_median_ms\":%.3f,"
        "\"cpu_p95_ms\":%.3f,\"peak_rss_kib\":%ld}\n",
        width, height, count, workload, startup_ms, wall[count / 2u],
        wall[(count * 95u - 1u) / 100u], wall[(count * 99u - 1u) / 100u], wall[count - 1u],
        cpu[count / 2u], cpu[(count * 95u - 1u) / 100u], usage.ru_maxrss);
    free(wall); free(cpu);
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
    kva_text_close();
    return 0;
}

static int backend_run(kva_chat *chat, const char *endpoint, const char *model,
                        const char *argv0, bool spoken, bool truncated)
{
    const kva_app_config config = { .ollama = endpoint, .model = model,
                                    .silent = !spoken, .provider = "espeak" };
    uint64_t deadline;
    unsigned int index;
    const char *prompts[] = {"Reply with exactly READY.", "Reply with exactly DONE."};
    if (truncated) { prompts[0] = "finish:\"length\""; prompts[1] = "remember"; }
    if (!kva_chat_start(chat, &config, argv0)) return 1;
    deadline = kva_monotonic_ns() + UINT64_C(10000000000);
    while (!chat->ready && !chat->error && kva_monotonic_ns() < deadline) {
        kva_chat_poll(chat);
        (void)usleep(1000u);
    }
    if (!chat->ready) {
        (void)fprintf(stderr, "Backend startup: %s\n", chat->status);
        return 1;
    }
    for (index = 0u; index < 2u; ++index) {
        assert(kva_chat_insert(chat, prompts[index], strlen(prompts[index])));
        assert(kva_chat_submit(chat));
        deadline = kva_monotonic_ns() + UINT64_C(180000000000);
        while (chat->busy && kva_monotonic_ns() < deadline) {
            kva_chat_poll(chat);
            (void)usleep(1000u);
        }
        if (truncated && index == 0u) {
            assert(chat->error && !chat->busy && chat->ready);
            assert(chat->count == 2u && chat->messages[1].interrupted);
            assert(strcmp(chat->messages[1].text, "Partial answer") == 0);
            assert(strstr(chat->status, "token limit") != NULL);
            assert(chat->control_pending == KVA_CHAT_CONTROL_NONE);
            continue;
        }
        if (chat->error || chat->busy) {
            (void)fprintf(stderr, "Backend reply: %s\n", chat->status);
            return 1;
        }
        if (truncated) {
            assert(chat->count == 4u && !chat->messages[3].interrupted);
            assert(strcmp(chat->messages[3].text, "Earlier: nothing") == 0);
            (void)puts("Truncated reply and retry: PASS");
        }
        (void)printf("Reply %u: %s\n", index + 1u, chat->messages[chat->count - 1u].text);
        if (spoken) {
            bool saw_speaking = false;
            bool saw_animation = false;
            deadline = kva_monotonic_ns() + UINT64_C(10000000000);
            do {
                kva_chat_poll(chat);
                saw_speaking = saw_speaking || chat->voice_speaking;
                saw_animation = saw_animation || (chat->voice_speaking && chat->animation.count > 0u);
                if (chat->voice_failed) break;
                (void)usleep(1000u);
            } while ((!saw_speaking || chat->voice_pending) && kva_monotonic_ns() < deadline);
            if (!saw_speaking || !saw_animation || chat->voice_failed || chat->voice_pending) {
                (void)fprintf(stderr, "Voice lifecycle: %s\n", chat->voice_status);
                return 1;
            }
            (void)puts("Voice lifecycle observed");
        }
    }
    return 0;
}

static void mic_command(int fd, const char *action)
{
    unsigned char raw[256];
    uint32_t kind;
    const ssize_t length = recv(fd, raw, sizeof raw, MSG_DONTWAIT);
    assert(length == (ssize_t)(16u + strlen(action)));
    (void)memcpy(&kind, raw + 4u, 4u);
    assert(ntohl(kind) == 8u);
    assert(memcmp(raw + 16u, action, strlen(action)) == 0);
}

static void test_microphone_controls(void)
{
    int pair[2];
    char raw[64];
    kva_chat *chat = calloc(1u, sizeof *chat);
    kittykb_event event = { .key = ' ', .action = KITTYKB_ACTION_PRESS };
    assert(chat != NULL);
    assert(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair) == 0);
    chat->fd = pair[0]; chat->child = -1; chat->focused = chat->ready = true;
    kva_chat_cycle_microphone(chat);
    mic_command(pair[1], "press");
    kva_chat_key(chat, &event);
    mic_command(pair[1], "down");
    assert(chat->mic_held && chat->mic_pending && chat->input_length == 0u);
    event.action = KITTYKB_ACTION_REPEAT;
    kva_chat_key(chat, &event);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) < 0 && errno == EAGAIN);
    event.action = KITTYKB_ACTION_RELEASE;
    event.modifiers = KITTYKB_MOD_SHIFT; /* Release still stops after a modifier changes. */
    kva_chat_key(chat, &event);
    mic_command(pair[1], "up");
    assert(!chat->mic_held);
    emit(pair[1], 112u, chat->mic_epoch, "hello world");
    emit(pair[1], 111u, chat->mic_epoch, "idle\nTranscribed");
    kva_chat_poll(chat);
    assert(chat->input_length == 0u && chat->count == 2u && chat->busy);
    mic_command(pair[1], "up");
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 27);
    assert(memcmp(raw + 16, "hello world", 11u) == 0);
    assert(!chat->mic_pending);
    event.action = KITTYKB_ACTION_PRESS;
    event.modifiers = KITTYKB_MOD_SHIFT;
    kva_chat_key(chat, &event);
    assert(strcmp(chat->input, " ") == 0);
    kva_chat_mic_focus(chat, false);
    mic_command(pair[1], "blur");
    emit(pair[1], 112u, chat->mic_epoch - 1u, "stale");
    kva_chat_poll(chat);
    assert(strcmp(chat->input, " ") == 0);
    kva_chat_mic_focus(chat, true);
    mic_command(pair[1], "focus");
    kva_chat_cycle_microphone(chat); mic_command(pair[1], "on");
    chat->busy = false;
    emit(pair[1], 112u, chat->mic_epoch, "second utterance");
    kva_chat_poll(chat);
    assert(chat->busy && chat->count == 4u && chat->input_length == 0u);
    mic_command(pair[1], "up");
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) > 16);
    kva_chat_cycle_microphone(chat); mic_command(pair[1], "off");
    assert(chat->mic_mode == 0u);
    (void)close(pair[1]); (void)close(pair[0]); free(chat);
}

static void test_codex_dropdowns(void)
{
    int pair[2];
    char raw[256];
    kva_chat *chat = calloc(1u, sizeof *chat);
    assert(chat != NULL);
    assert(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair) == 0);
    chat->fd = pair[0]; chat->child = -1; chat->ready = true;
    emit(pair[1], 113u, 0u, "gpt-6-luna\tlow,medium,max\ngpt-6-sol\tlow,high,ultra");
    emit(pair[1], 114u, 0u, "gpt-6-luna\nlow\n0");
    emit(pair[1], 101u, 0u, "codex");
    kva_chat_poll(chat);
    assert(chat->codex_count == 2u && strcmp(chat->codex_model, "gpt-6-luna") == 0);
    kva_chat_click(chat, 960, 900, 280, 132);
    assert(chat->codex_menu == 1u);
    kva_chat_click(chat, 960, 900, 280, 189);
    assert(chat->control_pending == KVA_CHAT_CONTROL_SELECT);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 29);
    assert(memcmp(raw + 16, "gpt-6-sol\nlow", 13u) == 0);
    emit(pair[1], 114u, chat->turn, "gpt-6-sol\nlow\n0");
    emit(pair[1], 101u, chat->turn, "codex");
    kva_chat_poll(chat);
    kva_chat_click(chat, 960, 900, 850, 132);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 24);
    assert(memcmp(raw + 16, "default\n", 8u) == 0);
    (void)close(pair[1]); (void)close(pair[0]); free(chat);
}

static void test_volume_controls(void)
{
    kva_chat *chat = calloc(1u, sizeof *chat);
    int pair[2];
    char raw[128];
    assert(chat != NULL && socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair) == 0);
    chat->fd = pair[0];
    chat->turn = 7u;
    emit(pair[1], 116u, 0u, "73\n"); /* Preference is independent of chat turn. */
    kva_chat_poll(chat);
    assert(chat->volume_ready && chat->volume == 73);
    kittyin_mouse_event mouse = { .action = KITTYIN_MOUSE_PRESS, .button = 1u };
    assert(kva_chat_volume_mouse(chat, 480, 420, 136, 140, &mouse));
    assert(chat->volume_dragging && chat->volume == 0);
    ssize_t size = recv(pair[1], raw, sizeof raw, MSG_DONTWAIT);
    assert(size == 25 && memcmp(raw + 16, "0\npreview", 9u) == 0);
    mouse.action = KITTYIN_MOUSE_MOVE;
    assert(kva_chat_volume_mouse(chat, 480, 420, 1000, 200, &mouse));
    assert(chat->volume == 100);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 27);
    mouse.action = KITTYIN_MOUSE_RELEASE;
    assert(kva_chat_volume_mouse(chat, 480, 420, 1000, 200, &mouse));
    assert(!chat->volume_dragging && chat->volume_focused);
    size = recv(pair[1], raw, sizeof raw, MSG_DONTWAIT);
    assert(size == 24 && memcmp(raw + 16, "100\nsave", 8u) == 0);
    key(chat, KITTYKB_KEY_LEFT, 0u);
    assert(chat->volume == 95);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 23);
    key(chat, KITTYKB_KEY_HOME, 0u);
    assert(chat->volume == 0);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 22);
    key(chat, KITTYKB_KEY_END, 0u);
    assert(chat->volume == 100);
    assert(recv(pair[1], raw, sizeof raw, MSG_DONTWAIT) == 24);
    key(chat, KITTYKB_KEY_TAB, 0u);
    assert(!chat->volume_focused);
    key(chat, 'x', 0u);
    assert(strcmp(chat->input, "x") == 0);
    emit(pair[1], 116u, 0u, "100\nVolume changed but could not be saved");
    kva_chat_poll(chat);
    assert(strstr(chat->volume_error, "could not be saved") != NULL);
    (void)close(pair[0]); (void)close(pair[1]); free(chat);
}

static void test_speech_animation_protocol(void)
{
    kva_chat *chat = calloc(1u, sizeof *chat);
    int pair[2];
    char message[256];
    assert(chat != NULL && socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair) == 0);
    chat->fd = pair[0];
    chat->voice_enabled = true;
    chat->turn = 7u;
    const uint64_t started = kva_monotonic_ns();
    (void)snprintf(message, sizeof message, "170\n%llu\nMama, five blue moons!",
                   (unsigned long long)started);
    emit(pair[1], 110u, 7u, "speaking\nSpeaking");
    emit(pair[1], 115u, 6u, message);
    kva_chat_poll(chat);
    assert(chat->animation.count == 0u);
    emit(pair[1], 115u, 7u, message);
    kva_chat_poll(chat);
    assert(chat->animation.count > 0u && chat->animation_started_ns == started);
    kva_chat_toggle_voice(chat);
    assert(!chat->voice_speaking && !chat->voice_enabled && chat->animation.count == 0u);
    emit(pair[1], 110u, 7u, "speaking\nQueued before mute");
    emit(pair[1], 115u, 7u, message); /* Already queued when mute was pressed. */
    kva_chat_poll(chat);
    assert(chat->animation.count == 0u && !chat->voice_enabled);
    kva_chat_toggle_voice(chat);
    emit(pair[1], 115u, 7u, message); /* Unmute must not revive the old phrase. */
    kva_chat_poll(chat);
    assert(chat->animation.count == 0u);
    (void)close(pair[0]); (void)close(pair[1]); free(chat);
}

int main(int argc, char **argv)
{
    kva_chat *chat = calloc(1u, sizeof *chat);
    int result = 0;
    assert(chat != NULL);
    chat->fd = -1;
    chat->child = -1;
    if ((argc == 2 || argc == 3) && strcmp(argv[1], "--default-backend") == 0) {
        result = backend_run(chat, NULL, NULL, argv[0], false, false);
        if (result == 0 && argc == 3) render_check(chat, argv[0], argv[2]);
    } else if (argc >= 2 && strcmp(argv[1], "--render-benchmark") == 0) {
        result = render_benchmark(chat, argc, argv);
        if (result != 0) (void)fputs("Usage: test-chat --render-benchmark WIDTH HEIGHT FRAMES empty|conversation|maximum|editor\n", stderr);
    } else if (argc >= 4 && (strcmp(argv[1], "--backend") == 0 || strcmp(argv[1], "--spoken-backend") == 0 ||
                            strcmp(argv[1], "--truncated-backend") == 0)) {
        result = backend_run(chat, argv[2], argv[3], argv[0], strcmp(argv[1], "--spoken-backend") == 0,
                             strcmp(argv[1], "--truncated-backend") == 0);
        if (result == 0 && argc == 5) render_check(chat, argv[0], argv[4]);
    } else {
        test_microphone_controls();
        test_volume_controls();
        test_speech_animation_protocol();
        test_codex_dropdowns();
        test_editing(chat);
        test_protocol(chat);
        test_text();
        test_vertical_editing();
        render_check(chat, argv[0], argc == 2 ? argv[1] : NULL);
        (void)puts("chat input, protocol and layout tests: PASS");
    }
    kva_chat_close(chat);
    free(chat);
    return result;
}
