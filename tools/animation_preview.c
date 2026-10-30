/* Offline A/B renderer. This file also compiles against the previous Avatar
 * headers/objects so both sides use the same storyboard, seed and geometry.
 * Story rows: start-seconds TAB end-seconds TAB emotion TAB spoken text.
 * stdout is raw RGBA at 30 fps; stderr contains render-only CPU timings.
 * No terminal, model, audio device or voice daemon is opened. */
#include "avatar_internal.h"
#include "chat.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef struct scene {
    double start;
    double end;
    kva_emotion emotion;
    char text[KVA_TEXT_CAPACITY + 1u];
} scene;

static uint64_t cpu_ns(void)
{
    struct timespec now;
    (void)clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &now);
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}

static bool number(const char *raw, long minimum, long maximum, int *result)
{
    char *end;
    errno = 0;
    const long value = strtol(raw, &end, 10);
    if (errno != 0 || end == raw || *end != '\0' || value < minimum || value > maximum) return false;
    *result = (int)value;
    return true;
}

static size_t read_story(FILE *file, scene *scenes)
{
    char row[8192];
    size_t count = 0u;
    while (fgets(row, sizeof row, file) != NULL) {
        char *end;
        if (count >= 64u) return 0u;
        scene *item = &scenes[count];
        item->start = strtod(row, &end);
        if (end == row || *end != '\t') return 0u;
        char *next = end + 1;
        item->end = strtod(next, &end);
        if (end == next || *end != '\t' || !isfinite(item->start) || !isfinite(item->end) ||
            item->start < 0.0 || item->end <= item->start ||
            (count > 0u && item->start < scenes[count - 1u].end)) return 0u;
        next = end + 1;
        end = strchr(next, '\t');
        if (end == NULL) return 0u;
        *end++ = '\0';
        if (!kva_emotion_parse(next, &item->emotion)) return 0u;
        end[strcspn(end, "\r\n")] = '\0';
        const size_t length = strlen(end);
        if (length > KVA_TEXT_CAPACITY || !kva_utf8_validate(end, length)) return 0u;
        (void)memcpy(item->text, end, length + 1u);
        ++count;
    }
    return ferror(file) ? 0u : count;
}

int main(int argc, char **argv)
{
    kva_art_pack pack = {0};
    kva_render_context render = {0};
    kva_state state;
    scene scenes[64];
    char error[KVA_STATUS_CAPACITY];
    int width, height, frames;
    size_t active = 64u;
    uint64_t render_cpu = 0u;
    int measured = 0;
    int result = EXIT_FAILURE;
#ifdef KVA_ANIMATION_VERSION
    kva_speech_plan plan = {0};
#endif
    if ((argc != 6 && argc != 7) || !number(argv[3], 216, 2048, &width) ||
        !number(argv[4], 238, 2048, &height) || !number(argv[5], 1, 18000, &frames) ||
        (argc == 7 && strcmp(argv[6], "--benchmark") != 0)) {
        (void)fputs("usage: animation-preview ART_ROOT STORY.tsv WIDTH HEIGHT FRAMES [--benchmark]\n", stderr);
        return EXIT_FAILURE;
    }
    FILE *story = fopen(argv[2], "r");
    if (story == NULL) return EXIT_FAILURE;
    const size_t count = read_story(story, scenes);
    (void)fclose(story);
    if (count == 0u || !kva_art_pack_load(&pack, argv[1], error, sizeof error) ||
        !kva_render_context_resize(&render, width, height) || !kva_text_init()) goto done;
    kva_state_init(&state, 4242u, KVA_MOTION_FULL);
    for (int frame = 0; frame < frames; ++frame) {
        const double time = (double)frame / 30.0;
        size_t selected = 64u;
        for (size_t i = 0u; i < count; ++i)
            if (time >= scenes[i].start && time < scenes[i].end) { selected = i; break; }
        const bool playing = selected != 64u && scenes[selected].text[0] != '\0';
        if (selected != active) {
            active = selected;
            if (active != 64u) kva_state_set_emotion(&state, scenes[active].emotion);
#ifdef KVA_ANIMATION_VERSION
            (void)kva_speech_plan_build(&plan, active != 64u ? scenes[active].text : NULL, 170);
#endif
        }
        for (unsigned int tick = 0u; tick < 2u; ++tick) {
#ifdef KVA_ANIMATION_VERSION
            const double elapsed = playing ? time - scenes[active].start + (double)tick / 60.0 : 0.0;
            kva_state_follow_speech(&state, &plan, (uint64_t)(elapsed * 1000.0), playing);
#else
            kva_state_set_speaking(&state, playing);
#endif
            kva_state_step(&state);
        }
        const uint64_t begin = cpu_ns();
        if (!kva_render_portrait(&render, &pack, &state)) goto done;
        const uint64_t elapsed = cpu_ns() - begin;
        if (frame >= 30) { render_cpu += elapsed; ++measured; }
        if (argc != 7) {
#ifdef KVA_ANIMATION_VERSION
            const char *label = "AFTER";
#else
            const char *label = "BEFORE";
#endif
            (void)kva_text_draw(&render.frame, 18, 8, label, strlen(label), 19, 0xffc472);
            const char *mood = kva_emotion_name(state.emotion);
            (void)kva_text_draw(&render.frame, 18, height - 100, mood, strlen(mood), 14, 0xc6b5ce);
            (void)kva_text_wrap(&render.frame, 18, height - 76, width - 36,
                playing ? scenes[active].text : "Pause", 16, 0xf1e8e4, -1, NULL, NULL);
            if (!sr_pack_rgba(&render.frame, render.rgba, render.rgba_capacity) ||
                fwrite(render.rgba, 1u, render.rgba_capacity, stdout) != render.rgba_capacity) goto done;
        }
    }
    (void)fprintf(stderr, "render_cpu_ms_per_frame=%.4f measured_frames=%d width=%d height=%d\n",
        measured > 0 ? (double)render_cpu / (double)measured / 1000000.0 : 0.0, measured, width, height);
#ifdef KVA_ANIMATION_VERSION
    (void)fprintf(stderr, "sprite_cache_bytes=%zu sprite_builds=%llu\n", render.sprite_bytes,
                   (unsigned long long)render.sprite_builds);
#if KVA_ANIMATION_VERSION >= 2
    (void)fprintf(stderr, "face_band_builds=%llu decoded_art_bytes=%zu\n",
                   (unsigned long long)render.face_builds, pack.decoded_bytes);
#endif
#endif
    result = EXIT_SUCCESS;
done:
    kva_render_context_clear(&render);
    kva_art_pack_clear(&pack);
    kva_text_close();
    return result;
}
