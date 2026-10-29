#include "avatar_internal.h"

#include <ctype.h>
#include <stdio.h>
#include <string.h>

static void printable_tail(const char *text, char *output, size_t capacity,
                           size_t maximum_characters)
{
    char converted[KVA_TEXT_CAPACITY + 1u];
    size_t source = 0u;
    size_t used = 0u;
    size_t start;

    if (capacity == 0u) return;
    while (text != NULL && text[source] != '\0' &&
           used + 1u < sizeof converted) {
        const unsigned char byte = (unsigned char)text[source++];
        if (byte >= 32u && byte <= 126u) {
            converted[used++] = (char)byte;
        } else if ((byte & 0xc0u) != 0x80u) {
            converted[used++] = '?';
        }
    }
    converted[used] = '\0';
    start = used > maximum_characters ? used - maximum_characters : 0u;
    if (used - start + 1u > capacity) start = used - (capacity - 1u);
    (void)memcpy(output, converted + start, used - start);
    output[used - start] = '\0';
}

static void status_text(const kva_speech_snapshot *speech,
                        const kva_state *state, char *output, size_t capacity)
{
    const char *voice_status;

    if (speech == NULL) voice_status = "visual mode";
    else if (speech->speaking) voice_status = "speaking - estimated timing";
    else if (!speech->daemon_available) voice_status = speech->status;
    else voice_status = speech->status[0] != '\0' ? speech->status : "voice ready";
    (void)snprintf(output, capacity, "%s  |  emotion: %s  |  motion: %s",
                   voice_status, kva_emotion_name(state->emotion),
                   kva_motion_mode_name(state->motion_mode));
}

static void draw_emotion_tabs(sr_canvas *frame, const kva_state *state,
                              int y, int scale)
{
    unsigned int index;
    int x = 18;

    for (index = 0u; index < KVA_EMOTION_COUNT; ++index) {
        char label[40];
        const int width = (int)strlen(kva_emotion_name((kva_emotion)index)) *
                          8 * scale + 20;
        if (x + width > frame->w - 12) break;
        (void)snprintf(label, sizeof label, "%u %s", index + 1u,
                       kva_emotion_name((kva_emotion)index));
        if (index == (unsigned int)state->emotion) {
            sr_fill_rect(frame, (float)x, (float)y, (float)width, 24.0f,
                         0x5c281f, 0.86f);
            sr_stroke_rect(frame, (float)x, (float)y, (float)width, 24.0f,
                           1.0f, 0xff9c39, 0.9f);
        }
        sr_text(frame, (float)(x + 6), (float)(y + 4), label,
                index == (unsigned int)state->emotion ? 0xffd79a : 0xb8adbd,
                1.0f, scale);
        x += width + 7;
    }
}

void kva_ui_draw(sr_canvas *frame, const kva_state *state, const char *text,
                 const kva_speech_snapshot *speech, bool interactive)
{
    char status[KVA_STATUS_CAPACITY + 96u];
    char display[160];
    const int scale = frame->w >= 1000 ? 2 : 1;
    const int composer_height = interactive ? 58 : 0;
    const int footer_height = interactive ? 94 : 46;
    const int panel_y = frame->h - footer_height;
    size_t maximum = frame->w > 80 ? (size_t)(frame->w / (8 * scale)) - 10u : 1u;

    sr_fill_rect(frame, 0.0f, 0.0f, (float)frame->w, 42.0f,
                 0x0a0b13, 0.76f);
    sr_text(frame, 16.0f, 10.0f, "KILIX AVATAR", 0xffb347, 1.0f, scale);
    status_text(speech, state, status, sizeof status);
    sr_text(frame, (float)(16 + 13 * 8 * scale), 10.0f, status,
            0xd7cbd9, 0.92f, 1);

    sr_fill_rect(frame, 0.0f, (float)panel_y, (float)frame->w,
                 (float)footer_height, 0x0a0b13, 0.88f);
    sr_line(frame, 0.0f, (float)panel_y, (float)frame->w,
            (float)panel_y, 1.0f, 0xff8a2c, 0.55f, 0, 0);
    if (!interactive) {
        sr_text_center(frame, (float)frame->w * 0.5f,
                       (float)(frame->h - 30), kva_emotion_name(state->emotion),
                       0xffd08a, 1.0f, scale);
        return;
    }
    draw_emotion_tabs(frame, state, panel_y + 7, 1);
    printable_tail(text, display, sizeof display, maximum);
    sr_fill_rect(frame, 15.0f, (float)(frame->h - composer_height),
                 (float)(frame->w - 30), 30.0f, 0x171723, 0.96f);
    sr_stroke_rect(frame, 15.0f, (float)(frame->h - composer_height),
                   (float)(frame->w - 30), 30.0f, 1.0f,
                   0x79412d, 0.9f);
    sr_text(frame, 24.0f, (float)(frame->h - composer_height + 7), "Say:",
            0xffaa4c, 1.0f, 1);
    sr_text(frame, 67.0f, (float)(frame->h - composer_height + 7), display,
            0xf2e9ed, 1.0f, 1);
    sr_text(frame, 18.0f, (float)(frame->h - 19),
            "Enter speak  Tab emotion  Ctrl-X stop  Ctrl-R motion  Esc quit",
            0xa89daa, 1.0f, 1);
}
