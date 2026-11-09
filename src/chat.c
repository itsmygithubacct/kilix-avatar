#include "chat.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

enum { CHAT_PACKET = 32768, CMD_SUBMIT = 1, CMD_CANCEL, CMD_RESET,
       CMD_SELECT, CMD_SHUTDOWN, CMD_REFRESH, CMD_VOICE, CMD_MIC, CMD_CODEX_CONFIG, CMD_CODEX_SETUP, CMD_VOLUME, EV_READY = 101, EV_MODELS, EV_DELTA,
       EV_DONE, EV_ERROR, EV_CANCELLED, EV_STATUS, EV_USER, EV_ANSWER, EV_VOICE, EV_MIC, EV_TRANSCRIPT, EV_CODEX_MODELS, EV_CODEX_SELECTION, EV_SPEECH_ANIMATION, EV_VOLUME };

static void copy_string(char *target, size_t capacity, const char *source)
{
    const size_t length = strlen(source);
    size_t count = length < capacity - 1u ? length : capacity - 1u;
    while (count > 0u && count < length && ((unsigned char)source[count] & 0xc0u) == 0x80u) --count;
    (void)memcpy(target, source, count);
    target[count] = '\0';
}

static bool send_packet(kva_chat *chat, uint32_t kind, uint32_t turn, const char *text)
{
    unsigned char raw[CHAT_PACKET + 16u];
    const size_t length = strlen(text);
    uint32_t number;
    ssize_t sent;
    if (chat->fd < 0 || length > CHAT_PACKET) return false;
    (void)memcpy(raw, "KVA1", 4u);
    number = htonl(kind); (void)memcpy(raw + 4u, &number, 4u);
    number = htonl(turn); (void)memcpy(raw + 8u, &number, 4u);
    number = htonl((uint32_t)length); (void)memcpy(raw + 12u, &number, 4u);
    (void)memcpy(raw + 16u, text, length);
    sent = send(chat->fd, raw, length + 16u, MSG_DONTWAIT | MSG_NOSIGNAL);
    if (sent == (ssize_t)(length + 16u)) return true;
    copy_string(chat->status, sizeof chat->status, "Chat connection is busy or unavailable. Please retry.");
    chat->error = true;
    return false;
}

static bool send_command(kva_chat *chat, uint32_t kind, const char *text)
{
    return send_packet(chat, kind, chat->turn, text);
}

static void microphone(kva_chat *chat, const char *action, bool invalidate)
{
    if (invalidate) ++chat->mic_epoch;
    (void)send_packet(chat, CMD_MIC, chat->mic_epoch, action);
    chat->mic_heartbeat = kva_monotonic_ns();
}

void kva_chat_cycle_microphone(kva_chat *chat)
{
    static const char *modes[] = {"off", "press", "on"};
    chat->mic_mode = (chat->mic_mode + 1u) % 3u;
    chat->mic_autosend = chat->mic_held = chat->mic_pending = chat->mic_error = false;
    microphone(chat, modes[chat->mic_mode], true);
    copy_string(chat->mic_status, sizeof chat->mic_status,
        chat->mic_mode == 1u ? "Hold Space to talk. Shift+Space types a space." :
        chat->mic_mode == 2u ? "Microphone on while this pane is focused." : "Microphone off");
}

void kva_chat_mic_focus(kva_chat *chat, bool focused)
{
    if (chat->focused == focused) return;
    chat->focused = focused;
    chat->mic_autosend = chat->mic_held = chat->mic_pending = false;
    if (chat->mic_epoch != 0u) microphone(chat, focused ? "focus" : "blur", true);
}

static kva_chat_message *add_message(kva_chat *chat, bool user, const char *text)
{
    kva_chat_message *message;
    if (chat->count >= KVA_CHAT_MESSAGES) {
        (void)memmove(chat->messages, chat->messages + 2u,
                      (KVA_CHAT_MESSAGES - 2u) * sizeof chat->messages[0]);
        chat->count -= 2u;
    }
    message = &chat->messages[chat->count++];
    *message = (kva_chat_message){0};
    message->user = user;
    copy_string(message->text, sizeof message->text, text);
    return message;
}

bool kva_chat_helper_path(char *path, size_t capacity, const char *argv0)
{
    char resolved[KVA_PATH_CAPACITY];
    const char *override = getenv("KILIX_AVATAR_SESSION");
    const char *candidates[] = {"session/kilix_avatar_session.py", NULL};
    char *slash;
    if (override != NULL && override[0] == '/') {
        copy_string(path, capacity, override);
        return access(path, R_OK) == 0;
    }
    if (realpath(argv0, resolved) != NULL && (slash = strrchr(resolved, '/')) != NULL) {
        *slash = '\0';
        if (snprintf(path, capacity, "%s/../lib/kilix-avatar/kilix_avatar_session.py", resolved) > 0 &&
            access(path, R_OK) == 0) return true;
        if (snprintf(path, capacity, "%s/../session/kilix_avatar_session.py", resolved) > 0 &&
            access(path, R_OK) == 0) return true;
        if (snprintf(path, capacity, "%s/session/kilix_avatar_session.py", resolved) > 0 &&
            access(path, R_OK) == 0) return true;
    }
    if (access(candidates[0], R_OK) == 0) {
        copy_string(path, capacity, candidates[0]);
        return true;
    }
    return false;
}


bool kva_chat_start(kva_chat *chat, const kva_app_config *config, const char *argv0)
{
    int pair[2];
    char path[KVA_PATH_CAPACITY];
    *chat = (kva_chat){ .fd = -1, .child = -1, .focused = true,
                        .persistent = config->conversation != NULL,
                        .control_pending = KVA_CHAT_CONTROL_REFRESH,
                        .voice_enabled = !config->silent, .volume = 100 };
    copy_string(chat->status, sizeof chat->status, "Connecting to your local model server...");
    if (!kva_chat_helper_path(path, sizeof path, argv0)) {
        copy_string(chat->status, sizeof chat->status, "Chat helper not found. Set KILIX_AVATAR_SESSION or install the application.");
        return false;
    }
    if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair) != 0) return false;
    chat->child = fork();
    if (chat->child == 0) {
        char descriptor[24];
        const char *args[24];
        char rate[16];
        size_t count = 0u;
        int null_fd;
        (void)close(pair[0]);
        (void)fcntl(pair[1], F_SETFD, 0);
        (void)snprintf(descriptor, sizeof descriptor, "%d", pair[1]);
        args[count++] = "python3";
        args[count++] = "-B";
        args[count++] = path;
        args[count++] = "--fd";
        args[count++] = descriptor;
        if (config->ollama != NULL) { args[count++] = "--ollama"; args[count++] = config->ollama; }
        if (config->managed_ollama) args[count++] = "--managed-ollama";
        if (config->model != NULL) { args[count++] = "--model"; args[count++] = config->model; }
        if (config->model_file != NULL) { args[count++] = "--model-file"; args[count++] = config->model_file; }
        if (config->conversation != NULL) { args[count++] = "--conversation"; args[count++] = config->conversation; }
        if (config->provider != NULL) { args[count++] = "--provider"; args[count++] = config->provider; }
        if (config->voice != NULL) { args[count++] = "--voice"; args[count++] = config->voice; }
        if (config->rate != 0) {
            (void)snprintf(rate, sizeof rate, "%d", config->rate);
            args[count++] = "--rate"; args[count++] = rate;
        }
        if (config->silent) args[count++] = "--no-voice";
        args[count] = NULL;
        null_fd = open("/dev/null", O_RDWR);
        if (null_fd >= 0) {
            (void)dup2(null_fd, STDIN_FILENO);
            (void)dup2(null_fd, STDOUT_FILENO);
            (void)dup2(null_fd, STDERR_FILENO);
            (void)close(null_fd);
        }
        execvp(args[0], (char *const *)args);
        _exit(127);
    }
    (void)close(pair[1]);
    if (chat->child < 0) { (void)close(pair[0]); return false; }
    chat->fd = pair[0];
    return true;
}

void kva_chat_close(kva_chat *chat)
{
    unsigned int attempts;
    int status;
    if (chat->fd >= 0) {
        ++chat->turn;
        (void)send_command(chat, CMD_SHUTDOWN, "");
        (void)shutdown(chat->fd, SHUT_RDWR);
        (void)close(chat->fd);
        chat->fd = -1;
    }
    if (chat->child > 0) {
        for (attempts = 0u; attempts < 200u; ++attempts) {
            if (waitpid(chat->child, &status, WNOHANG) != 0) break;
            (void)usleep(10000u);
        }
        if (attempts == 200u) {
            (void)kill(chat->child, SIGTERM);
            for (attempts = 0u; attempts < 30u; ++attempts) {
                if (waitpid(chat->child, &status, WNOHANG) != 0) break;
                (void)usleep(10000u);
            }
            if (attempts == 30u) {
                (void)kill(chat->child, SIGKILL);
                (void)waitpid(chat->child, &status, 0);
            }
        }
        chat->child = -1;
    }
    kva_render_context_clear(&chat->portrait);
}

void kva_chat_poll(kva_chat *chat)
{
    unsigned int limit;
    if (chat->fd < 0) return;
    if (chat->mic_epoch != 0u && kva_monotonic_ns() - chat->mic_heartbeat > UINT64_C(500000000))
        microphone(chat, "heartbeat", false);
    for (limit = 0u; limit < 32u; ++limit) {
        unsigned char raw[CHAT_PACKET + 17u];
        uint32_t kind, turn, length;
        const ssize_t count = recv(chat->fd, raw, sizeof raw - 1u, MSG_DONTWAIT | MSG_TRUNC);
        char *text = (char *)raw + 16u;
        if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return;
        if (count <= 0) {
            if (!chat->error) copy_string(chat->status, sizeof chat->status, "Chat service disconnected. Reopen the application to reconnect.");
            chat->busy = false;
            chat->control_pending = KVA_CHAT_CONTROL_NONE;
            chat->voice_pending = chat->voice_speaking = false;
            chat->ready = false;
            chat->error = true;
            (void)close(chat->fd);
            chat->fd = -1;
            return;
        }
        if (count < 16 || count > CHAT_PACKET + 16 || memcmp(raw, "KVA1", 4u) != 0) goto invalid;
        (void)memcpy(&kind, raw + 4u, 4u); kind = ntohl(kind);
        (void)memcpy(&turn, raw + 8u, 4u); turn = ntohl(turn);
        (void)memcpy(&length, raw + 12u, 4u); length = ntohl(length);
        if (length != (uint32_t)count - 16u || memchr(text, 0, length) != NULL ||
            !kva_utf8_validate(text, length)) goto invalid;
        raw[count] = '\0';
        if (kind == EV_MIC || kind == EV_TRANSCRIPT) {
            if (turn != chat->mic_epoch) continue;
            if (kind == EV_TRANSCRIPT) {
                const bool space = chat->input_length > 0u && chat->cursor > 0u && chat->input[chat->cursor - 1u] != ' ';
                if (length + chat->input_length + (space ? 1u : 0u) > KVA_TEXT_CAPACITY) {
                    chat->mic_error = chat->error = true;
                    chat->mic_mode = 0u;
                    microphone(chat, "off", true);
                    copy_string(chat->status, sizeof chat->status, "Message is full. Shorten it and dictate again.");
                } else {
                    if (space) (void)kva_chat_insert(chat, " ", 1u);
                    (void)kva_chat_insert(chat, text, length);
                    chat->mic_pending = false;
                    if (length > 0u && chat->mic_mode != 0u && chat->focused) {
                        chat->mic_autosend = true;
                        if (!chat->mic_held && kva_chat_submit(chat)) chat->mic_autosend = false;
                    }
                }
            } else {
                char *detail = strchr(text, '\n');
                if (detail == NULL) goto invalid;
                *detail++ = '\0';
                chat->mic_pending = strcmp(text, "recording") == 0 || strcmp(text, "preparing") == 0 || strcmp(text, "finishing") == 0;
                chat->mic_error = strcmp(text, "error") == 0;
                copy_string(chat->mic_status, sizeof chat->mic_status, detail);
            }
            continue;
        }
        if (kind == EV_VOLUME) {
            char *end;
            const long volume = strtol(text, &end, 10);
            if (end == text || *end != '\n' || volume < 0 || volume > 100) goto invalid;
            if (!chat->volume_dragging) chat->volume = (int)volume;
            chat->volume_ready = true;
            copy_string(chat->volume_error, sizeof chat->volume_error, end + 1);
            continue;
        }
        if (turn != chat->turn) continue;
        if (kind == EV_CODEX_MODELS) {
            char *save = NULL;
            chat->codex_count = 0u;
            for (char *row = strtok_r(text, "\n", &save); row && chat->codex_count < 64u; row = strtok_r(NULL, "\n", &save)) {
                char *levels = strchr(row, '\t');
                if (!levels) goto invalid;
                *levels++ = '\0';
                copy_string(chat->codex_models[chat->codex_count], 101u, row);
                copy_string(chat->codex_efforts[chat->codex_count++], 96u, levels);
            }
        } else if (kind == EV_CODEX_SELECTION) {
            char *effort = strchr(text, '\n');
            if (!effort) goto invalid;
            *effort++ = '\0';
            char *saved = strchr(effort, '\n');
            chat->codex_default = saved && strcmp(saved + 1, "1") == 0;
            if (saved) *saved = '\0';
            copy_string(chat->codex_model, sizeof chat->codex_model, text);
            copy_string(chat->codex_effort, sizeof chat->codex_effort, effort);
        } else if (kind == EV_READY) {
            if (chat->control_pending == KVA_CHAT_CONTROL_RESET) {
                chat->count = 0u;
                chat->scroll = chat->max_scroll = 0;
                chat->content_height = 0;
                chat->last_prompt[0] = '\0';
            }
            chat->control_pending = KVA_CHAT_CONTROL_NONE;
            copy_string(chat->model, sizeof chat->model, text);
            chat->ready = text[0] != '\0';
            chat->busy = false;
            chat->error = false;
            copy_string(chat->status, sizeof chat->status, "Ready when you are");
        } else if (kind == EV_MODELS) {
            char *token;
            char *save = NULL;
            chat->model_count = 0u;
            for (token = strtok_r(text, "\n", &save); token != NULL;
                 token = strtok_r(NULL, "\n", &save)) {
                if (strlen(token) > 192u || chat->model_count >= KVA_CHAT_MODELS) goto invalid;
                copy_string(chat->models[chat->model_count++], 193u, token);
            }
        } else if (kind == EV_USER || kind == EV_ANSWER) {
            if (length > KVA_CHAT_ANSWER) goto invalid;
            (void)add_message(chat, kind == EV_USER, text);
        } else if (kind == EV_DELTA) {
            kva_chat_message *message;
            size_t used;
            if (!chat->busy || chat->count == 0u) continue;
            message = &chat->messages[chat->count - 1u];
            if (message->user) goto invalid;
            used = strlen(message->text);
            if (used + length > KVA_CHAT_ANSWER) goto invalid;
            (void)memcpy(message->text + used, text, length + 1u);
            copy_string(chat->status, sizeof chat->status, "Writing a reply");
        } else if (kind == EV_DONE) {
            chat->busy = false;
            copy_string(chat->status, sizeof chat->status, "Ready when you are");
        } else if (kind == EV_CANCELLED) {
            if (chat->control_pending != KVA_CHAT_CONTROL_CANCEL) goto invalid;
            if (strncmp(text, "completed\n", 10u) == 0) {
                kva_chat_message *message;
                if (length <= 10u || length - 10u > KVA_CHAT_ANSWER || chat->count == 0u) goto invalid;
                message = &chat->messages[chat->count - 1u];
                if (message->user) goto invalid;
                copy_string(message->text, sizeof message->text, text + 10u);
                message->interrupted = false;
                message->layout_height = 0;
            } else if (strcmp(text, "partial") != 0) goto invalid;
            chat->control_pending = KVA_CHAT_CONTROL_NONE;
            copy_string(chat->status, sizeof chat->status, chat->ready ?
                        "Reply stopped. You can edit and send another message." :
                        "Connection stopped. Press Retry to reconnect.");
        } else if (kind == EV_ERROR) {
            if (chat->busy && chat->control_pending == KVA_CHAT_CONTROL_NONE && chat->count > 0u)
                chat->messages[chat->count - 1u].interrupted = true;
            if (chat->control_pending == KVA_CHAT_CONTROL_REFRESH) chat->ready = false;
            chat->busy = false;
            chat->control_pending = KVA_CHAT_CONTROL_NONE;
            chat->error = true;
            copy_string(chat->status, sizeof chat->status, text);
        } else if (kind == EV_STATUS) {
            copy_string(chat->status, sizeof chat->status, text);
        } else if (kind == EV_SPEECH_ANIMATION) {
            char *end;
            unsigned long long started;
            long rate;
            const uint64_t now = kva_monotonic_ns();
            errno = 0;
            rate = strtol(text, &end, 10);
            if (errno != 0 || end == text || *end != '\n' || rate < 0 || rate > 1000) goto invalid;
            text = end + 1;
            if (*text < '0' || *text > '9') goto invalid;
            started = strtoull(text, &end, 10);
            if (errno != 0 || end == text || *end != '\n' || started == 0u ||
                started > now + UINT64_C(1000000000)) goto invalid;
            if (!chat->voice_enabled || started < chat->animation_not_before_ns) continue;
            if (chat->animation.count == 0u || chat->animation_rate != (int)rate ||
                strcmp(chat->animation_text, end + 1) != 0) {
                if (!kva_speech_plan_build(&chat->animation, end + 1, (int)rate)) goto invalid;
                copy_string(chat->animation_text, sizeof chat->animation_text, end + 1);
                chat->animation_rate = (int)rate;
            }
            chat->animation_started_ns = (uint64_t)started;
        } else if (kind == EV_VOICE) {
            char *detail = strchr(text, '\n');
            if (detail == NULL) goto invalid;
            *detail++ = '\0';
            if (strcmp(text, "idle") != 0 && strcmp(text, "muted") != 0 &&
                strcmp(text, "unavailable") != 0 && strcmp(text, "error") != 0 &&
                strcmp(text, "waiting") != 0 && strcmp(text, "preparing") != 0 &&
                strcmp(text, "speaking") != 0) goto invalid;
            if (chat->voice_toggle_pending &&
                ((strcmp(text, "muted") == 0) == chat->voice_enabled)) continue;
            chat->voice_toggle_pending = false;
            chat->voice_enabled = strcmp(text, "muted") != 0;
            chat->voice_failed = strcmp(text, "unavailable") == 0 || strcmp(text, "error") == 0;
            chat->voice_speaking = strcmp(text, "speaking") == 0;
            chat->voice_pending = chat->voice_speaking || strcmp(text, "preparing") == 0 || strcmp(text, "waiting") == 0;
            copy_string(chat->voice_status, sizeof chat->voice_status, detail);
        } else goto invalid;
        continue;
invalid:
        kva_chat_cancel(chat);
        chat->error = true;
        copy_string(chat->status, sizeof chat->status, "Chat service sent an invalid message.");
        return;
    }
}

bool kva_chat_submit(kva_chat *chat)
{
    const char *p = chat->input;
    while (*p == ' ' || *p == '\n' || *p == '\t') ++p;
    if (chat->mic_mode == 1u && (chat->mic_held || chat->mic_pending)) return false;
    if (*p == '\0' || chat->busy || !chat->ready || chat->control_pending != KVA_CHAT_CONTROL_NONE) return false;
    if (chat->mic_mode != 0u) microphone(chat, "up", true);
    chat->codex_menu = 0u;
    ++chat->turn;
    if (!send_command(chat, CMD_SUBMIT, chat->input)) { --chat->turn; return false; }
    chat->animation.count = 0u;
    chat->voice_speaking = chat->voice_pending = false;
    (void)add_message(chat, true, chat->input);
    (void)add_message(chat, false, "");
    copy_string(chat->last_prompt, sizeof chat->last_prompt, chat->input);
    chat->input[0] = '\0';
    chat->input_length = chat->cursor = 0u;
    chat->busy = true;
    chat->error = false;
    chat->confirm_reset = false;
    chat->scroll = 0;
    chat->started_ns = kva_monotonic_ns();
    copy_string(chat->status, sizeof chat->status, "Thinking");
    return true;
}

void kva_chat_cancel(kva_chat *chat)
{
    chat->codex_menu = 0u;
    if (chat->mic_mode != 0u) {
        chat->mic_mode = 0u;
        chat->mic_autosend = chat->mic_held = chat->mic_pending = false;
        microphone(chat, "cancel", true);
    }
    const bool discovering = chat->control_pending == KVA_CHAT_CONTROL_REFRESH && !chat->busy;
    if (chat->control_pending != KVA_CHAT_CONTROL_NONE &&
        chat->control_pending != KVA_CHAT_CONTROL_REFRESH &&
        chat->control_pending != KVA_CHAT_CONTROL_SELECT) return;
    if (!chat->busy && !chat->voice_pending && chat->control_pending != KVA_CHAT_CONTROL_REFRESH &&
        chat->control_pending != KVA_CHAT_CONTROL_SELECT) return;
    ++chat->turn;
    if (!send_command(chat, CMD_CANCEL, "")) { --chat->turn; return; }
    chat->animation.count = 0u;
    chat->voice_speaking = chat->voice_pending = false;
    if (chat->busy && chat->count > 0u) chat->messages[chat->count - 1u].interrupted = true;
    chat->busy = false;
    chat->control_pending = KVA_CHAT_CONTROL_CANCEL;
    copy_string(chat->status, sizeof chat->status,
                discovering ? "Stopping the model connection..." : "Stopping the current reply...");
}

void kva_chat_reset(kva_chat *chat)
{
    if (chat->control_pending != KVA_CHAT_CONTROL_NONE) return;
    if (chat->busy || chat->voice_pending) {
        kva_chat_cancel(chat);
        chat->confirm_reset = true;
        return;
    }
    if (chat->count > 0u && !chat->confirm_reset) {
        chat->confirm_reset = true;
        copy_string(chat->status, sizeof chat->status, "Press New chat again to clear this conversation.");
        return;
    }
    ++chat->turn;
    if (!send_command(chat, CMD_RESET, "")) { --chat->turn; return; }
    chat->control_pending = KVA_CHAT_CONTROL_RESET;
    chat->confirm_reset = false;
    copy_string(chat->status, sizeof chat->status, "Clearing this conversation...");
}

void kva_chat_codex_setup(kva_chat *chat)
{
    if (chat->busy || chat->control_pending != KVA_CHAT_CONTROL_NONE) return;
    ++chat->turn;
    if (!send_command(chat, CMD_CODEX_SETUP, "")) --chat->turn;
    else chat->control_pending = KVA_CHAT_CONTROL_SELECT;
}

void kva_chat_codex_config(kva_chat *chat, const char *model, const char *effort)
{
    char text[128];
    if (chat->busy || chat->voice_pending || chat->control_pending != KVA_CHAT_CONTROL_NONE) return;
    (void)snprintf(text, sizeof text, "%s\n%s", model, effort);
    ++chat->turn;
    if (!send_command(chat, CMD_CODEX_CONFIG, text)) --chat->turn;
    else chat->control_pending = KVA_CHAT_CONTROL_SELECT;
}

void kva_chat_cycle_model(kva_chat *chat)
{
    size_t index;
    if (chat->busy || chat->model_count == 0u || chat->control_pending != KVA_CHAT_CONTROL_NONE) return;
    for (index = 0u; index < chat->model_count; ++index)
        if (strcmp(chat->model, chat->models[index]) == 0) break;
    index = (index + 1u) % chat->model_count;
    kva_chat_select_model(chat, index);
}

void kva_chat_select_model(kva_chat *chat, size_t index)
{
    if (chat->busy || index >= chat->model_count || chat->control_pending != KVA_CHAT_CONTROL_NONE) return;
    ++chat->turn;
    if (!send_command(chat, CMD_SELECT, chat->models[index])) --chat->turn;
    else {
        chat->animation.count = 0u;
        chat->voice_speaking = chat->voice_pending = false;
        chat->control_pending = KVA_CHAT_CONTROL_SELECT;
        copy_string(chat->status, sizeof chat->status, "Selecting model...");
    }
}

void kva_chat_refresh(kva_chat *chat)
{
    if (chat->busy || chat->control_pending != KVA_CHAT_CONTROL_NONE) return;
    ++chat->turn;
    if (!send_command(chat, CMD_REFRESH, "")) { --chat->turn; return; }
    chat->animation.count = 0u;
    chat->voice_speaking = chat->voice_pending = false;
    chat->control_pending = KVA_CHAT_CONTROL_REFRESH;
    chat->ready = false;
    chat->error = false;
    copy_string(chat->status, sizeof chat->status, "Reconnecting to the local model server...");
}

void kva_chat_set_volume(kva_chat *chat, int volume, bool save)
{
    char payload[32];
    if (!chat->volume_ready) return;
    if (volume < 0) volume = 0;
    if (volume > 100) volume = 100;
    if (volume == chat->volume && !save) return;
    (void)snprintf(payload, sizeof payload, "%d\n%s", volume, save ? "save" : "preview");
    if (send_command(chat, CMD_VOLUME, payload)) chat->volume = volume;
}

void kva_chat_toggle_voice(kva_chat *chat)
{
    const bool enable = !chat->voice_enabled || chat->voice_failed;
    if (send_command(chat, CMD_VOICE, enable ? "1" : "0")) {
        chat->voice_enabled = enable;
        chat->voice_toggle_pending = true;
        chat->voice_speaking = chat->voice_pending = false;
        chat->animation.count = 0u;
        chat->animation_not_before_ns = kva_monotonic_ns();
    }
}

bool kva_chat_insert(kva_chat *chat, const char *text, size_t length)
{
    if (length > KVA_TEXT_CAPACITY - chat->input_length || memchr(text, 0, length) != NULL ||
        !kva_utf8_validate(text, length)) return false;
    (void)memmove(chat->input + chat->cursor + length, chat->input + chat->cursor,
                  chat->input_length - chat->cursor + 1u);
    (void)memcpy(chat->input + chat->cursor, text, length);
    chat->input_length += length;
    chat->cursor += length;
    chat->vertical_move = false;
    chat->confirm_reset = false;
    return true;
}

static size_t previous_character(const char *text, size_t offset)
{
    if (offset == 0u) return 0u;
    --offset;
    while (offset > 0u && ((unsigned char)text[offset] & 0xc0u) == 0x80u) --offset;
    return offset;
}

static size_t next_character(const char *text, size_t offset, size_t length)
{
    if (offset >= length) return length;
    ++offset;
    while (offset < length && ((unsigned char)text[offset] & 0xc0u) == 0x80u) ++offset;
    return offset;
}

void kva_chat_key(kva_chat *chat, const kittykb_event *key)
{
    const bool ctrl = (key->modifiers & KITTYKB_MOD_CTRL) != 0u;
    const bool shift = (key->modifiers & KITTYKB_MOD_SHIFT) != 0u;
    const bool press = key->action == KITTYKB_ACTION_PRESS;
    uint32_t letter = key->key;
    size_t start, end;
    if (letter >= 'A' && letter <= 'Z') letter += 32u;
    if (press && key->key == KITTYKB_KEY_TAB) {
        chat->volume_focused = !chat->volume_focused;
        return;
    }
    if (key->action != KITTYKB_ACTION_RELEASE && chat->volume_focused) {
        int volume = chat->volume;
        if (key->key == KITTYKB_KEY_LEFT || key->key == KITTYKB_KEY_DOWN) volume -= shift ? 1 : 5;
        else if (key->key == KITTYKB_KEY_RIGHT || key->key == KITTYKB_KEY_UP) volume += shift ? 1 : 5;
        else if (key->key == KITTYKB_KEY_HOME) volume = 0;
        else if (key->key == KITTYKB_KEY_END) volume = 100;
        else if (key->key == KITTYKB_KEY_ENTER || key->key == KITTYKB_KEY_ESCAPE) {
            chat->volume_focused = false;
            return;
        } else if (ctrl) goto composer_key;
        else return;
        kva_chat_set_volume(chat, volume, true);
        return;
    }
composer_key:
    if (press && ctrl && letter == 'd') {
        kva_chat_cycle_microphone(chat);
        return;
    }
    if (key->key == ' ' && key->action == KITTYKB_ACTION_RELEASE && chat->mic_held) {
        chat->mic_held = false;
        microphone(chat, "up", false);
        if (chat->mic_autosend && kva_chat_submit(chat)) chat->mic_autosend = false;
        return;
    }
    if (key->key == ' ' && chat->mic_mode == 1u && !ctrl && !shift &&
        (key->modifiers & KITTYKB_MOD_ALT) == 0u) {
        if (press && !chat->mic_held && !chat->mic_pending && chat->focused &&
                   !chat->busy && !chat->voice_pending && chat->ready) {
            chat->mic_autosend = false;
            chat->mic_held = chat->mic_pending = true;
            chat->mic_error = false;
            microphone(chat, "down", true);
            copy_string(chat->mic_status, sizeof chat->mic_status, "Opening microphone…");
        }
        return;
    }
    if (!press && key->action != KITTYKB_ACTION_REPEAT) return;
    if (key->key != KITTYKB_KEY_UP && key->key != KITTYKB_KEY_DOWN)
        chat->vertical_move = false;
    if (press && key->key == KITTYKB_KEY_ENTER) {
        if (shift) (void)kva_chat_insert(chat, "\n", 1u);
        else (void)kva_chat_submit(chat);
    } else if (press && ((ctrl && letter == 'x') || key->key == KITTYKB_KEY_ESCAPE)) {
        kva_chat_cancel(chat);
    } else if (press && ctrl && letter == 'n') {
        kva_chat_reset(chat);
    } else if (press && ctrl && letter == 'm') {
        kva_chat_cycle_model(chat);
    } else if (press && key->key == KITTYKB_KEY_F5) {
        kva_chat_refresh(chat);
    } else if (ctrl && letter == 'u') {
        chat->input[0] = '\0'; chat->input_length = chat->cursor = 0u;
    } else if (key->key == KITTYKB_KEY_HOME) chat->cursor = 0u;
    else if (key->key == KITTYKB_KEY_END) chat->cursor = chat->input_length;
    else if (key->key == KITTYKB_KEY_LEFT) chat->cursor = previous_character(chat->input, chat->cursor);
    else if (key->key == KITTYKB_KEY_RIGHT) chat->cursor = next_character(chat->input, chat->cursor, chat->input_length);
    else if (key->key == KITTYKB_KEY_PAGE_UP) chat->scroll += 240;
    else if (key->key == KITTYKB_KEY_PAGE_DOWN) chat->scroll = chat->scroll > 240 ? chat->scroll - 240 : 0;
    else if (key->key == KITTYKB_KEY_UP && chat->input_length == 0u && chat->last_prompt[0] != '\0')
        (void)kva_chat_insert(chat, chat->last_prompt, strlen(chat->last_prompt));
    else if (key->key == KITTYKB_KEY_UP || key->key == KITTYKB_KEY_DOWN) {
        if (!chat->vertical_move) chat->vertical_x = -1;
        chat->cursor = kva_text_move_vertical(chat->input,
            chat->composer_width > 0 ? chat->composer_width : 469, 18, chat->cursor,
            key->key == KITTYKB_KEY_UP ? -1 : 1, &chat->vertical_x);
        chat->vertical_move = true;
    }
    else if (key->key == KITTYKB_KEY_BACKSPACE || key->key == KITTYKB_KEY_DELETE) {
        start = key->key == KITTYKB_KEY_BACKSPACE ? previous_character(chat->input, chat->cursor) : chat->cursor;
        end = key->key == KITTYKB_KEY_BACKSPACE ? chat->cursor : next_character(chat->input, chat->cursor, chat->input_length);
        if (ctrl && key->key == KITTYKB_KEY_BACKSPACE)
            while (start > 0u && chat->input[start - 1u] != ' ') start = previous_character(chat->input, start);
        (void)memmove(chat->input + start, chat->input + end, chat->input_length - end + 1u);
        chat->input_length -= end - start;
        chat->cursor = start;
    } else if (!ctrl && (key->modifiers & KITTYKB_MOD_ALT) == 0u) {
        unsigned int i;
        for (i = 0u; i < (key->text_length > 0u ? key->text_length : 1u); ++i) {
            const uint32_t scalar = key->text_length > 0u ? key->text[i] : key->key;
            char encoded[5] = {0};
            size_t length = 0u;
            if (scalar < 0x20u || scalar == 0x7fu || (scalar >= 0xe000u && scalar <= 0xf8ffu)) continue;
            if (kva_utf8_append(encoded, sizeof encoded, &length, scalar))
                (void)kva_chat_insert(chat, encoded, length);
        }
    }
}

void kva_chat_paste(kva_chat *chat, const kittyin_paste_event *paste)
{
    size_t i;
    for (i = 0u; i < paste->length; ++i) {
        unsigned char c = paste->bytes[i];
        if (c == '\r') c = '\n';
        if (c < 0x20u && c != '\n' && c != '\t') continue;
        if (c == 0x7fu) continue;
        if (chat->paste_length >= KVA_TEXT_CAPACITY) chat->paste_overflow = true;
        else chat->paste[chat->paste_length++] = (char)c;
    }
    if (paste->final) {
        if (chat->paste_overflow || !kva_chat_insert(chat, chat->paste, chat->paste_length)) {
            copy_string(chat->status, sizeof chat->status, "Paste exceeds 4096 bytes or contains invalid text; nothing was inserted.");
            chat->error = true;
        }
        chat->paste_length = 0u;
        chat->paste_overflow = false;
    }
}
