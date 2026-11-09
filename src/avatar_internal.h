#ifndef KILIX_AVATAR_INTERNAL_H
#define KILIX_AVATAR_INTERNAL_H

#include "kilix_avatar.h"
#include "kilix_assets.h"
#include "kitty_terminal_session.h"
#include "soft_raster.h"

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define KVA_PATH_CAPACITY 4096u
#define KVA_STATUS_CAPACITY 256u
#define KVA_PROVIDER_CAPACITY 64u
#define KVA_VOICE_CAPACITY 64u

typedef struct kva_art_image {
    sr_canvas canvas;
} kva_art_image;

typedef struct kva_art_pack {
    kva_art_image emotions[KVA_EMOTION_COUNT];
    kva_art_image visemes[KVA_VISEME_COUNT];
    char root[KVA_PATH_CAPACITY];
    size_t decoded_bytes;
    bool loaded;
} kva_art_pack;

typedef enum kva_speech_command {
    KVA_SPEECH_COMMAND_NONE = 0,
    KVA_SPEECH_COMMAND_SAY,
    KVA_SPEECH_COMMAND_STOP
} kva_speech_command;

typedef struct kva_speech_snapshot {
    bool daemon_available;
    bool engine_available;
    bool speaking;
    bool request_owned;
    bool coarse_sync;
    uint64_t utterance_id;
    uint64_t playback_started_ns;
    char text[KVA_TEXT_CAPACITY + 1u];
    char status[KVA_STATUS_CAPACITY];
} kva_speech_snapshot;

typedef struct kva_speech {
    pthread_t thread;
    pthread_mutex_t mutex;
    pthread_cond_t condition;
    kva_speech_command command;
    char pending_text[KVA_TEXT_CAPACITY + 1u];
    char active_text[KVA_TEXT_CAPACITY + 1u];
    uint64_t utterance_id;
    uint64_t playback_started_ns;
    char provider[KVA_PROVIDER_CAPACITY];
    char voice[KVA_VOICE_CAPACITY];
    char socket_path[KVA_PATH_CAPACITY];
    char daemon_path[KVA_PATH_CAPACITY];
    char status[KVA_STATUS_CAPACITY];
    int rate;
    uint64_t pending_visual_until_ns;
    bool thread_started;
    bool quit;
    bool daemon_available;
    bool engine_available;
    bool speaking;
    bool request_owned;
    bool saw_speaking;
    bool silent;
} kva_speech;

typedef struct kva_render_context {
    sr_canvas frame;
    uint8_t *rgba;
    size_t rgba_capacity;
    /* Display-sized, feathered plates. Lazy, bounded, and retained while
     * breathing moves/scales them; never a Cartesian atlas of all poses. */
    struct {
        sr_canvas canvas;
        int x;
        int y;
    } sprites[KVA_EMOTION_COUNT + KVA_VISEME_COUNT];
    const kva_art_pack *sprite_pack;
    int sprite_size;
    size_t sprite_bytes;
    uint64_t sprite_builds;
    /* Independent upper-head, eye and muzzle bands: a blink rebuilds only
     * the eye band. Whole-head breathing and speech reuse these surfaces. */
    sr_canvas face_bands[3];
    uint32_t face_keys[3][12];
    bool face_valid[3];
    uint64_t face_builds;
} kva_render_context;

typedef struct kva_app_config {
    kva_emotion emotion;
    kva_motion_mode motion_mode;
    const char *initial_text;
    const char *provider;
    const char *voice;
    const char *asset_root;
    const char *headless_output;
    const char *ollama;
    bool managed_ollama;
    const char *model;
    const char *model_file;
    const char *conversation;
    int terminal_fd;
    int rate;
    int headless_width;
    int headless_height;
    double headless_time;
    double duration;
    uint64_t seed;
    bool initial_speaking;
    bool silent;
    bool demo;
    bool chat;
} kva_app_config;

bool kva_art_find_root(const char *override_root, const char *argv0,
                       char *destination, size_t capacity);
bool kva_art_pack_load(kva_art_pack *pack, const char *root,
                       char *error, size_t error_capacity);
void kva_art_pack_clear(kva_art_pack *pack);

bool kva_render_context_resize(kva_render_context *render, int width,
                               int height);
void kva_render_context_clear(kva_render_context *render);
bool kva_render_frame(kva_render_context *render, const kva_art_pack *pack,
                      const kva_state *state, const char *text,
                      const kva_speech_snapshot *speech, bool interactive);
bool kva_render_portrait(kva_render_context *render, const kva_art_pack *pack,
                         const kva_state *state);

void kva_ui_draw(sr_canvas *frame, const kva_state *state, const char *text,
                 const kva_speech_snapshot *speech, bool interactive);

bool kva_speech_init(kva_speech *speech, const char *provider,
                     const char *voice, int rate, bool silent,
                     char *error, size_t error_capacity);
void kva_speech_destroy(kva_speech *speech, bool stop_owned_speech);
bool kva_speech_say(kva_speech *speech, const char *text);
void kva_speech_stop(kva_speech *speech);
void kva_speech_snapshot_read(kva_speech *speech,
                              kva_speech_snapshot *snapshot);

int kva_app_run(const kva_app_config *config, const char *argv0);
int kva_headless_run(const kva_app_config *config, const char *argv0);

uint64_t kva_monotonic_ns(void);

#endif /* KILIX_AVATAR_INTERNAL_H */
