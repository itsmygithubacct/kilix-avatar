#include "chat.h"

#include <stdio.h>
#include <string.h>

enum { BODY = 18, LINE = 27 };
static const uint32_t ink = 0xece8e4;
static const uint32_t muted = 0xa4a3b4;
static const uint32_t accent = 0xffb06b;

typedef struct chat_layout {
    int left;
    int width;
    int top;
    int bottom;
    int composer;
    int sidebar;
} chat_layout;

static chat_layout layout_for(int width, int height)
{
    const int sidebar = width >= 800 ? 238 : 0;
    return (chat_layout){ .left = sidebar + 24, .width = width - sidebar - 48,
        .top = 162, .bottom = height - 180, .composer = height - 132,
        .sidebar = sidebar };
}

static void label(sr_canvas *frame, int x, int y, const char *text,
                   int size, uint32_t color)
{
    (void)kva_text_draw(frame, x, y, text, strlen(text), size, color);
}

static void box(sr_canvas *frame, int x, int y, int width, int height,
                 uint32_t color)
{
    sr_fill_round_rect(frame, (float)x, (float)y, (float)width, (float)height,
                        10.0f, color, 1.0f);
}

static void button(sr_canvas *frame, int x, int y, int width, const char *text,
                    bool primary)
{
    box(frame, x, y, width, 36, primary ? 0xffac65 : 0x292936);
    label(frame, x + (width - kva_text_width(text, strlen(text), 14)) / 2,
          y + 8, text, 14, primary ? 0x25180f : ink);
}

static void ellipsis(sr_canvas *frame, int x, int y, int width,
                      const char *text, int size, uint32_t color)
{
    size_t length = strlen(text);
    const bool truncated = kva_text_width(text, length, size) > width;
    if (truncated) {
        width -= kva_text_width("...", 3u, size);
        while (length > 0u && kva_text_width(text, length, size) > width) {
            --length;
            while (length > 0u && ((unsigned char)text[length] & 0xc0u) == 0x80u) --length;
        }
    }
    x += kva_text_draw(frame, x, y, text, length, size, color);
    if (truncated) label(frame, x, y, "...", size, color);
}

static int message_height(kva_chat_message *message, int width)
{
    const size_t length = strlen(message->text);
    if (message->layout_width != width || message->layout_length != length || message->layout_height == 0) {
        message->layout_height = kva_text_wrap(NULL, 0, 0, width, message->text,
                                                BODY, ink, -1, NULL, NULL);
        message->layout_width = width;
        message->layout_length = length;
    }
    return message->layout_height + (message->interrupted ? 27 : 0) + 62;
}

static void draw_transcript(sr_canvas *frame, kva_chat *chat, chat_layout layout)
{
    size_t index;
    int total = 0;
    int y;
    const int visible = layout.bottom - layout.top;
    const int text_width = layout.width - 44;
    for (index = 0u; index < chat->count; ++index)
        total += message_height(&chat->messages[index], text_width);
    if (chat->scroll > 0 && chat->content_width == layout.width && total > chat->content_height)
        chat->scroll += total - chat->content_height;
    chat->content_width = layout.width;
    chat->content_height = total;
    chat->max_scroll = total > visible ? total - visible : 0;
    if (chat->scroll > chat->max_scroll) chat->scroll = chat->max_scroll;
    if (chat->scroll < 0) chat->scroll = 0;
    y = layout.top - chat->max_scroll + chat->scroll;
    sr_canvas_set_clip(frame, layout.left, layout.top, layout.width, visible);
    for (index = 0u; index < chat->count; ++index) {
        kva_chat_message *message = &chat->messages[index];
        const int height = message_height(message, text_width);
        if (y + height >= layout.top && y < layout.bottom) {
            box(frame, layout.left, y, layout.width - 10, height - 12,
                  message->user ? 0x262634 : 0x1c1c28);
            label(frame, layout.left + 16, y + 12, message->user ? "YOU" : "KILIX", 12,
                    message->user ? muted : accent);
            if (message->text[0] == '\0')
                label(frame, layout.left + 16, y + 37, message->interrupted ? "No reply received." : "Thinking...", BODY, muted);
            else
                (void)kva_text_wrap(frame, layout.left + 16, y + 35, text_width,
                                    message->text, BODY, ink, -1, NULL, NULL);
            if (message->interrupted)
                label(frame, layout.left + 16, y + height - 43,
                        "Incomplete reply · not added to model history", 12, 0xd6a98a);
        }
        y += height;
    }
    sr_canvas_reset_clip(frame);
    if (chat->max_scroll > 0) {
        int thumb = visible * visible / (total > 0 ? total : 1);
        if (thumb < 24) thumb = 24;
        box(frame, layout.left + layout.width - 4,
              layout.top + (int)((int64_t)(visible - thumb) * (chat->max_scroll - chat->scroll) / chat->max_scroll),
              3, thumb, 0x626070);
    }
}

static void draw_empty(sr_canvas *frame, chat_layout layout)
{
    const int available = layout.bottom - layout.top;
    const int y = layout.top + (available < 100 ? 0 : 16);
    sr_canvas_set_clip(frame, layout.left, layout.top, layout.width, available);
    label(frame, layout.left + 14, y, "Hello, I'm Kilix.", available < 100 ? 24 : 28, ink);
    if (available >= 120)
        (void)kva_text_wrap(frame, layout.left + 14, y + 48, layout.width - 32,
            "Ask a question, think through an idea, or make something together.", BODY, muted, -1, NULL, NULL);
    if (layout.bottom - y > 180) {
        box(frame, layout.left + 14, y + 129, layout.width - 38, 43, 0x252530);
        label(frame, layout.left + 28, y + 139, "Help me make a plan", 16, accent);
    }
    if (layout.bottom - y > 236) {
        box(frame, layout.left + 14, y + 182, layout.width - 38, 43, 0x252530);
        label(frame, layout.left + 28, y + 192, "Explain something interesting", 16, accent);
    }
    sr_canvas_reset_clip(frame);
}

static const char *model_label(const char *model)
{
    if (strcmp(model, "codex") == 0) return "Codex";
    if (strcmp(model, "qwen3.5-4b-q4km") == 0) return "Qwen3.5-4B Q4_K_M · llama.cpp";
    if (strcmp(model, "qwen3:0.6b") == 0) return "Low / Fast · Qwen 0.6B";
    if (strcmp(model, "qwen3:4b-instruct-2507-q4_K_M") == 0) return "Medium / Mid · Qwen 4B";
    if (strcmp(model, "qwen3:8b") == 0) return "High / Slow · Qwen 8B";
    if (strcmp(model, "qwen3.8:27b") == 0) return "Max / Slowest · Qwen 27B";
    return model[0] ? model : "Not connected";
}

static bool tier_buttons(const kva_chat *chat, int width)
{
    return width >= 800 && (chat->model_count == 4u || chat->model_count == 5u) && strcmp(chat->models[0], "qwen3:0.6b") == 0;
}

static size_t effort_choices(const kva_chat *chat, char values[8][16])
{
    char buffer[96];
    size_t count = 0u;
    for (size_t i = 0u; i < chat->codex_count; ++i) {
        if (strcmp(chat->codex_models[i], chat->codex_model) != 0) continue;
        (void)snprintf(buffer, sizeof buffer, "%s", chat->codex_efforts[i]);
        char *save = NULL;
        for (char *v = strtok_r(buffer, ",", &save); v && count < 8u; v = strtok_r(NULL, ",", &save))
            (void)snprintf(values[count++], 16u, "%s", v);
        break;
    }
    return count;
}

static int menu_rows(int height) { return (height - 210) / 28 < 10 ? (height - 210) / 28 : 10; }

bool kva_chat_render(kva_render_context *render, const kva_art_pack *pack,
                     const kva_state *state, kva_chat *chat)
{
    sr_canvas *frame = &render->frame;
    chat_layout layout = layout_for(frame->w, frame->h);
    const bool codex = strcmp(chat->model, "codex") == 0;
    if (codex) layout.top += 42;
    int cursor_x = layout.left + 16;
    int cursor_y = 0;
    int text_height;
    char counter[64];
    char progress[640];
    const char *status;
    if (frame->w < KVA_CHAT_MIN_WIDTH || frame->h < KVA_CHAT_MIN_HEIGHT) {
        sr_clear(frame, 0x14141e);
        label(frame, 12, 14, "Enlarge this terminal to chat", 18, ink);
        label(frame, 12, 46, "Needs 480 x 420 usable pixels", 13, muted);
        label(frame, 12, 74, "Esc: stop reply  ·  Ctrl+Q: quit", 13, accent);
        return sr_pack_rgba(frame, render->rgba, render->rgba_capacity);
    }
    if (chat->composer_width != layout.width - 123) chat->vertical_move = false;
    chat->composer_width = layout.width - 123;
    sr_clear(frame, 0x14141e);
    if (chat->portrait.frame.w != 216 && !kva_render_context_resize(&chat->portrait, 216, 238)) return false;
    if (!kva_render_portrait(&chat->portrait, pack, state)) return false;
    if (!layout.sidebar)
        sr_blit_scaled(frame, &chat->portrait.frame, 14, 6, 66, 72, 1.0f);
    label(frame, layout.sidebar ? 24 : 88, 18, "Kilix", 28, ink);
    label(frame, layout.sidebar ? 25 : 89, 52,
          codex ? "CODEX COMPANION" : layout.sidebar ? "YOUR LOCAL COMPANION" : "LOCAL COMPANION", 10, accent);
    button(frame, frame->w - 118, 25, 94, chat->confirm_reset ? "Clear chat?" : "New chat", false);
    if (frame->w >= 520) {
        const int model_left = layout.sidebar ? layout.left : 224;
        label(frame, model_left, 19, "MODEL · CLICK TO CHANGE", 10, muted);
        if (tier_buttons(chat, frame->w)) {
            const int cell = (frame->w - model_left - 134) / (int)chat->model_count;
            for (size_t i = 0u; i < chat->model_count; ++i) {
                const int x = model_left + (int)i * cell;
                const bool selected = strcmp(chat->model, chat->models[i]) == 0;
                box(frame, x, 38, cell - 5, 28, selected ? 0x453a36 : 0x23232f);
                ellipsis(frame, x + 8, 43, cell - 21, model_label(chat->models[i]), 13, selected ? accent : ink);
            }
        } else {
            box(frame, model_left, 38, frame->w - model_left - 134, 28, 0x23232f);
            ellipsis(frame, model_left + 10, 43, frame->w - model_left - 154,
                     model_label(chat->model), 13, ink);
        }
    }
    sr_fill_rect(frame, 24.0f, 82.0f, (float)(frame->w - 48), 1.0f, 0x34323f, 1.0f);
    if (layout.sidebar) {
        sr_blit(frame, &chat->portrait.frame, 14, 99);
        label(frame, 32, 354, "A spark of conversation.", 14, accent);
        (void)kva_text_wrap(frame, 32, 386, 181,
            codex ? "Codex handles your requests. The system voice speaks locally. Workspace and logs are saved on this machine." : "Local model and speech. Mic: Off / Press / On. Your conversation stays here.", 13, muted, -1, NULL, NULL);
        if (frame->h >= 720) {
            label(frame, 32, frame->h - 148, "Enter  Send", 12, muted);
            label(frame, 32, frame->h - 123, "Shift+Enter  New line", 12, muted);
            label(frame, 32, frame->h - 98, "Esc  Stop reply", 12, muted);
            label(frame, 32, frame->h - 73, "PgUp / PgDn  Scroll", 12, muted);
            label(frame, 32, frame->h - 48, "Ctrl+Q  Quit", 12, muted);
        }
    }
    if (!codex) ellipsis(frame, layout.left, 95, layout.width - 238,
                        chat->persistent ? "SAVED CONVERSATION" : "TEMPORARY CONVERSATION", 11, muted);
    box(frame, layout.left + layout.width - 108, 91, 108, 24, 0x292936);
    label(frame, layout.left + layout.width - 100, 95,
          chat->voice_failed ? "Retry voice" : chat->voice_enabled ? "Voice on" : "Voice off", 11,
          chat->voice_failed ? 0xf5a29d : chat->voice_enabled ? accent : muted);
    box(frame, layout.left + layout.width - 224, 91, 108, 24, 0x292936);
    label(frame, layout.left + layout.width - 216, 95,
          chat->mic_mode == 1u ? "Mic: Press" : chat->mic_mode == 2u ? "Mic: On" : "Mic: Off", 11,
          chat->mic_error ? 0xf5a29d : chat->mic_mode != 0u ? accent : muted);
    {
        const int left = layout.left + 112;
        const int length = layout.width - 164;
        const int y = layout.top - 22;
        const int level = chat->volume < 0 ? 0 : chat->volume > 100 ? 100 : chat->volume;
        const float fill = (float)length * (float)level / 100.0f;
        char value[8];
        (void)snprintf(value, sizeof value, "%d%%", level);
        label(frame, layout.left, y - 8, "Avatar volume", 12, chat->volume_focused ? accent : muted);
        sr_fill_round_rect(frame, (float)left, (float)y - 2.0f, (float)length, 4.0f, 2.0f, 0x4b4655, 1.0f);
        if (fill > 0.0f) sr_fill_round_rect(frame, (float)left, (float)y - 2.0f, fill, 4.0f, 2.0f, accent, 1.0f);
        if (chat->volume_focused) sr_fill_circle(frame, (float)left + fill, (float)y, 8.0f, ink, 1.0f);
        sr_fill_circle(frame, (float)left + fill, (float)y, 6.0f, chat->volume_ready ? accent : muted, 1.0f);
        label(frame, layout.left + layout.width - 40, y - 8, value, 12, ink);
    }
    if (chat->count == 0u) draw_empty(frame, layout);
    else draw_transcript(frame, chat, layout);
    if (chat->scroll > 0) {
        button(frame, layout.left + layout.width - 150, layout.bottom - 40, 132, "Jump to latest", false);
    }
    sr_fill_circle(frame, (float)(layout.left + 4), (float)(layout.composer - 23),
                     3.0f, chat->error ? 0xf58a86 : chat->busy ? accent : 0x94cbb3, 1.0f);
    status = !chat->busy && !chat->error && chat->control_pending == KVA_CHAT_CONTROL_NONE &&
             (chat->voice_failed || chat->voice_pending) ? chat->voice_status : chat->status;
    if (!chat->busy && !chat->voice_pending && chat->mic_mode != 0u && chat->mic_status[0] != '\0')
        status = chat->mic_status;
    if (chat->volume_error[0] != '\0') status = chat->volume_error;
    else if (chat->volume_focused) status = "Avatar volume: arrows adjust, Home mutes, End sets 100%, Tab returns to chat";
    if (chat->busy && chat->started_ns != 0u) {
        const uint64_t now = kva_monotonic_ns();
        const uint64_t seconds = now >= chat->started_ns ? (now - chat->started_ns) / UINT64_C(1000000000) : 0u;
        (void)snprintf(progress, sizeof progress, "%s · %llus · Esc to stop",
                      status, (unsigned long long)seconds);
        status = progress;
    }
    ellipsis(frame, layout.left + 15, layout.composer - 33, layout.width - 30,
             status, 13, chat->error || chat->voice_failed ? 0xf5a29d : muted);
    box(frame, layout.left, layout.composer, layout.width, 91, 0x22222e);
    sr_stroke_round_rect(frame, (float)layout.left, (float)layout.composer,
                          (float)layout.width, 91.0f, 10.0f, 1.0f, 0x55505c, 1.0f);
    text_height = kva_text_wrap(NULL, layout.left + 16, 0, layout.width - 123,
        chat->input, BODY, ink, (int)chat->cursor, &cursor_x, &cursor_y);
    if (cursor_y - chat->composer_scroll > LINE * 2) chat->composer_scroll = cursor_y - LINE * 2;
    if (cursor_y < chat->composer_scroll) chat->composer_scroll = cursor_y;
    if (text_height <= LINE * 3) chat->composer_scroll = 0;
    sr_canvas_set_clip(frame, layout.left + 12, layout.composer + 5, layout.width - 116, 80);
    if (chat->input_length == 0u)
        label(frame, layout.left + 16, layout.composer + 10,
                "Message Kilix...", BODY, muted);
    else
        (void)kva_text_wrap(frame, layout.left + 16, layout.composer + 6 - chat->composer_scroll,
                            layout.width - 123, chat->input, BODY, ink, -1, NULL, NULL);
    if (chat->focused && state->tick % 60u < 36u)
        sr_fill_rect(frame, (float)cursor_x, (float)(layout.composer + 8 + cursor_y - chat->composer_scroll),
                      1.5f, (float)(BODY + 3), accent, 1.0f);
    sr_canvas_reset_clip(frame);
    button(frame, layout.left + layout.width - 88, layout.composer + 29, 76,
             (chat->control_pending == KVA_CHAT_CONTROL_REFRESH || chat->control_pending == KVA_CHAT_CONTROL_SELECT) ? "Stop" :
             chat->control_pending != KVA_CHAT_CONTROL_NONE ? "Wait" :
             chat->busy || chat->voice_pending ? "Stop" : chat->ready ? "Send" : "Retry", true);
    (void)snprintf(counter, sizeof counter, "%zu / 4096", chat->input_length);
    label(frame, layout.left + layout.width - kva_text_width(counter, strlen(counter), 10),
          frame->h - 28, counter, 10, muted);
    label(frame, layout.left, frame->h - 28,
          chat->busy ? "Reply in progress · Enter to send when ready" :
          chat->mic_mode == 1u ? "Hold Space: talk · Release: send · Shift+Space: space" :
          "Enter to send · Ctrl+D: microphone mode", 10, muted);
    if (codex) {
        button(frame, layout.left, 88, 112, "Codex setup", false);
        char heading[140];
        const int half = (layout.width - 122) / 2;
        (void)snprintf(heading, sizeof heading, "Model: %s  v", chat->codex_model);
        box(frame, layout.left, 121, half - 6, 32, 0x292936);
        ellipsis(frame, layout.left + 9, 128, half - 24, heading, 13, ink);
        (void)snprintf(heading, sizeof heading, "Effort: %s  v", chat->codex_effort);
        box(frame, layout.left + half, 121, half - 6, 32, 0x292936);
        ellipsis(frame, layout.left + half + 9, 128, half - 24, heading, 13, ink);
        button(frame, layout.left + layout.width - 118, 120, 118,
               chat->codex_default ? "Default saved" : "Set default", false);
        if (chat->codex_menu) {
            char efforts[8][16];
            const size_t count = chat->codex_menu == 1u ? chat->codex_count : effort_choices(chat, efforts);
            const int x = layout.left + (chat->codex_menu == 2u ? half : 0);
            const int rows = menu_rows(frame->h);
            if (chat->codex_offset < 0) chat->codex_offset = 0;
            if (chat->codex_offset >= (int)count) chat->codex_offset = count ? (int)count - 1 : 0;
            box(frame, x, 155, half - 6, rows * 28 + 8, 0x393947);
            for (int i = 0; i < rows && i + chat->codex_offset < (int)count; ++i) {
                const size_t index = (size_t)(i + chat->codex_offset);
                ellipsis(frame, x + 9, 160 + i * 28, half - 24,
                         chat->codex_menu == 1u ? chat->codex_models[index] : efforts[index], 13, ink);
            }
        }
    }
    return sr_pack_rgba(frame, render->rgba, render->rgba_capacity);
}

bool kva_chat_volume_mouse(kva_chat *chat, int width, int height, int x, int y,
                           const kittyin_mouse_event *mouse)
{
    chat_layout layout = layout_for(width, height);
    if (strcmp(chat->model, "codex") == 0) layout.top += 42;
    if (!chat->volume_ready || chat->codex_menu || width < KVA_CHAT_MIN_WIDTH || height < KVA_CHAT_MIN_HEIGHT) return false;
    const int left = layout.left + 112;
    const int length = layout.width - 164;
    const bool inside = x >= layout.left && x < layout.left + layout.width &&
                        y >= layout.top - 36 && y < layout.top - 8;
    if (mouse->action == KITTYIN_MOUSE_WHEEL && inside) {
        kva_chat_set_volume(chat, chat->volume + (int)mouse->wheel_y * 5, true);
        chat->volume_focused = true;
        return true;
    }
    if (mouse->action == KITTYIN_MOUSE_PRESS && mouse->button == 1u && inside) {
        chat->volume_dragging = chat->volume_focused = true;
    } else if (!chat->volume_dragging) return false;
    if (mouse->action == KITTYIN_MOUSE_PRESS || mouse->action == KITTYIN_MOUSE_MOVE ||
        mouse->action == KITTYIN_MOUSE_RELEASE) {
        const bool save = mouse->action == KITTYIN_MOUSE_RELEASE;
        const int position = x < left ? 0 : x > left + length ? length : x - left;
        kva_chat_set_volume(chat, (position * 100 + length / 2) / length, save);
        if (save) chat->volume_dragging = false;
    }
    return true;
}

void kva_chat_click(kva_chat *chat, int width, int height, int x, int y)
{
    chat->volume_focused = false;
    chat_layout layout = layout_for(width, height);
    const bool codex = strcmp(chat->model, "codex") == 0;
    if (codex) layout.top += 42;
    if (width < KVA_CHAT_MIN_WIDTH || height < KVA_CHAT_MIN_HEIGHT) return;
    if (codex && !chat->busy && chat->control_pending == KVA_CHAT_CONTROL_NONE) {
        const int half = (layout.width - 122) / 2;
        if (y >= 121 && y < 156 && x >= layout.left + layout.width - 118 && x < layout.left + layout.width) {
            kva_chat_codex_config(chat, "default", "");
            return;
        }
        if (y >= 121 && y < 153 && x >= layout.left && x < layout.left + half * 2) {
            const unsigned int menu = x < layout.left + half ? 1u : 2u;
            chat->codex_menu = chat->codex_menu == menu ? 0u : menu;
            chat->codex_offset = 0;
            return;
        }
        if (chat->codex_menu) {
            const int left = layout.left + (chat->codex_menu == 2u ? half : 0);
            if (x >= left && x < left + half && y >= 155 && y < 155 + menu_rows(height) * 28) {
                const size_t index = (size_t)((y - 155) / 28 + chat->codex_offset);
                char efforts[8][16];
                if (chat->codex_menu == 1u && index < chat->codex_count) {
                    char effort[16];
                    (void)snprintf(effort, sizeof effort, "%s", chat->codex_effort);
                    if (!strstr(chat->codex_efforts[index], effort)) {
                        const size_t n = strcspn(chat->codex_efforts[index], ",");
                        (void)snprintf(effort, sizeof effort, "%.*s", (int)n, chat->codex_efforts[index]);
                    }
                    kva_chat_codex_config(chat, chat->codex_models[index], effort);
                } else if (chat->codex_menu == 2u && index < effort_choices(chat, efforts))
                    kva_chat_codex_config(chat, chat->codex_model, efforts[index]);
            }
            chat->codex_menu = 0u;
            return;
        }
    }

    if (codex && x >= layout.left && x < layout.left + 112 && y >= 88 && y < 120) {
        kva_chat_codex_setup(chat);
        return;
    }
    if (x >= width - 118 && y >= 25 && y < 61) kva_chat_reset(chat);
    else if (x >= layout.left + layout.width - 108 && y >= 91 && y < 115)
        kva_chat_toggle_voice(chat);
    else if (x >= layout.left + layout.width - 224 && x < layout.left + layout.width - 116 && y >= 91 && y < 115)
        kva_chat_cycle_microphone(chat);
    else if (x >= (layout.sidebar ? layout.left : 224) && x < width - 134 && y >= 38 && y < 66)
    {
        if (tier_buttons(chat, width)) {
            const int left = layout.sidebar ? layout.left : 224;
            const int cell = (width - left - 134) / (int)chat->model_count;
            kva_chat_select_model(chat, (size_t)((x - left) / cell));
        } else kva_chat_cycle_model(chat);
    }
    else if (x >= layout.left + layout.width - 88 && y >= layout.composer && y < layout.composer + 91) {
        if (chat->busy || chat->voice_pending || chat->control_pending == KVA_CHAT_CONTROL_REFRESH || chat->control_pending == KVA_CHAT_CONTROL_SELECT) kva_chat_cancel(chat);
        else if (!chat->ready) kva_chat_refresh(chat);
        else (void)kva_chat_submit(chat);
    } else if (chat->scroll > 0 && x >= layout.left + layout.width - 150 && y >= layout.bottom - 40 && y < layout.bottom)
        chat->scroll = 0;
    else if (x >= layout.left + 12 && x < layout.left + layout.width - 104 &&
             y >= layout.composer + 5 && y < layout.composer + 85) {
        chat->cursor = kva_text_hit_test(chat->input, layout.width - 123, BODY,
            x - layout.left - 16, y - layout.composer - 6 + chat->composer_scroll);
        chat->vertical_move = false;
        kva_chat_mic_focus(chat, true);
    }
    else if (chat->count == 0u && x >= layout.left + 14 && x < layout.left + layout.width - 24) {
        const char *prompt = layout.bottom - layout.top - 16 > 180 &&
            y >= layout.top + 145 && y < layout.top + 188 ?
            "Help me make a plan. Ask me what I want to accomplish first." :
            layout.bottom - layout.top - 16 > 236 && y >= layout.top + 198 && y < layout.top + 241 ?
            "Explain something interesting about the natural world." : NULL;
        if (prompt != NULL && chat->input_length == 0u)
            (void)kva_chat_insert(chat, prompt, strlen(prompt));
    }
}
