#ifndef KILIX_AVATAR_CHAT_H
#define KILIX_AVATAR_CHAT_H

#include "avatar_internal.h"
#include <sys/types.h>

#define KVA_CHAT_MESSAGES 64u
#define KVA_CHAT_ANSWER 16384u
#define KVA_CHAT_MODELS 64u
#define KVA_CHAT_MIN_WIDTH 480
#define KVA_CHAT_MIN_HEIGHT 420

typedef enum kva_chat_control {
    KVA_CHAT_CONTROL_NONE,
    KVA_CHAT_CONTROL_RESET,
    KVA_CHAT_CONTROL_SELECT,
    KVA_CHAT_CONTROL_REFRESH,
    KVA_CHAT_CONTROL_CANCEL
} kva_chat_control;

typedef struct kva_chat_message {
    char text[KVA_CHAT_ANSWER + 1u];
    bool user;
    bool interrupted;
    size_t layout_length;
    int layout_width;
    int layout_height;
} kva_chat_message;

typedef struct kva_chat {
    int fd;
    pid_t child;
    uint32_t turn;
    kva_chat_message messages[KVA_CHAT_MESSAGES];
    size_t count;
    char model[193];
    char models[KVA_CHAT_MODELS][193];
    size_t model_count;
    char codex_model[101];
    char codex_effort[16];
    char codex_models[64][101];
    char codex_efforts[64][96];
    size_t codex_count;
    unsigned int codex_menu;
    int codex_offset;
    bool codex_default;
    char status[512];
    char input[KVA_TEXT_CAPACITY + 1u];
    size_t input_length;
    size_t cursor;
    char last_prompt[KVA_TEXT_CAPACITY + 1u];
    char paste[KVA_TEXT_CAPACITY + 1u];
    size_t paste_length;
    bool paste_overflow;
    bool ready;
    bool busy;
    kva_chat_control control_pending;
    bool error;
    bool voice_enabled;
    bool voice_failed;
    bool voice_pending;
    bool voice_speaking;
    bool voice_toggle_pending;
    char voice_status[512];
    int volume;
    bool volume_ready;
    bool volume_dragging;
    bool volume_focused;
    char volume_error[256];
    kva_speech_plan animation;
    char animation_text[KVA_TEXT_CAPACITY + 1u];
    int animation_rate;
    uint64_t animation_started_ns;
    uint64_t animation_not_before_ns;
    unsigned int mic_mode; /* 0 off, 1 hold Space, 2 continuous while focused */
    uint32_t mic_epoch;
    bool mic_held;
    bool mic_pending;
    bool mic_autosend;
    bool mic_error;
    char mic_status[512];
    uint64_t mic_heartbeat;

    bool confirm_reset;
    bool persistent;
    bool focused;
    int scroll;
    int max_scroll;
    int composer_scroll;
    int composer_width;
    int vertical_x;
    bool vertical_move;
    int content_height;
    int content_width;
    uint64_t started_ns;
    kva_render_context portrait;
} kva_chat;

bool kva_chat_start(kva_chat *chat, const kva_app_config *config,
                    const char *argv0);
bool kva_chat_helper_path(char *path, size_t capacity, const char *argv0);
void kva_chat_close(kva_chat *chat);
void kva_chat_poll(kva_chat *chat);
bool kva_chat_submit(kva_chat *chat);
void kva_chat_cancel(kva_chat *chat);
void kva_chat_reset(kva_chat *chat);
void kva_chat_cycle_model(kva_chat *chat);
void kva_chat_codex_setup(kva_chat *chat);
void kva_chat_codex_config(kva_chat *chat, const char *model, const char *effort);
void kva_chat_select_model(kva_chat *chat, size_t index);
void kva_chat_refresh(kva_chat *chat);
void kva_chat_toggle_voice(kva_chat *chat);
void kva_chat_set_volume(kva_chat *chat, int volume, bool save);
bool kva_chat_volume_mouse(kva_chat *chat, int width, int height, int x, int y,
                           const kittyin_mouse_event *mouse);
void kva_chat_cycle_microphone(kva_chat *chat);
void kva_chat_mic_focus(kva_chat *chat, bool focused);
void kva_chat_click(kva_chat *chat, int width, int height, int x, int y);
bool kva_chat_insert(kva_chat *chat, const char *text, size_t length);
void kva_chat_key(kva_chat *chat, const kittykb_event *key);
void kva_chat_paste(kva_chat *chat, const kittyin_paste_event *paste);
bool kva_chat_render(kva_render_context *render, const kva_art_pack *pack,
                     const kva_state *state, kva_chat *chat);
int kva_chat_run(const kva_app_config *config, const char *argv0);

bool kva_text_init(void);
void kva_text_close(void);
int kva_text_width(const char *text, size_t length, int size);
int kva_text_draw(sr_canvas *frame, int x, int y, const char *text,
                  size_t length, int size, uint32_t color);
int kva_text_wrap(sr_canvas *frame, int x, int y, int width, const char *text,
                  int size, uint32_t color, int cursor, int *cursor_x, int *cursor_y);
size_t kva_text_hit_test(const char *text, int width, int size, int x, int y);
size_t kva_text_move_vertical(const char *text, int width, int size,
                              size_t cursor, int direction, int *preferred_x);

#endif
