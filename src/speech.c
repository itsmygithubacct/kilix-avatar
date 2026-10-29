#include "avatar_internal.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

enum {
    SPEECH_REPLY_CAPACITY = 65536,
    SPEECH_REQUEST_CAPACITY = 32768,
    SPEECH_CONNECT_TIMEOUT_MS = 350,
    SPEECH_REPLY_TIMEOUT_MS = 2500,
    SPEECH_START_TIMEOUT_MS = 6000,
    SPEECH_VISUAL_GRACE_MS = 900
};

typedef enum exchange_result {
    EXCHANGE_OK = 0,
    EXCHANGE_UNAVAILABLE,
    EXCHANGE_IO_ERROR,
    EXCHANGE_BAD_REPLY
} exchange_result;

uint64_t kva_monotonic_ns(void)
{
    struct timespec now;

    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0u;
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) +
           (uint64_t)now.tv_nsec;
}

static bool executable_file(const char *path)
{
    struct stat information;
    return path != NULL && path[0] != '\0' && stat(path, &information) == 0 &&
           S_ISREG(information.st_mode) && access(path, X_OK) == 0;
}

static bool copy_text(char *destination, size_t capacity, const char *source)
{
    size_t length;

    if (destination == NULL || capacity == 0u || source == NULL) return false;
    length = strlen(source);
    if (length + 1u > capacity) return false;
    (void)memcpy(destination, source, length + 1u);
    return true;
}

static bool find_on_path(const char *name, char *destination, size_t capacity)
{
    const char *path = getenv("PATH");
    const char *cursor;

    if (path == NULL) return false;
    cursor = path;
    while (*cursor != '\0') {
        const char *end = strchr(cursor, ':');
        const size_t length = end != NULL ? (size_t)(end - cursor)
                                           : strlen(cursor);
        char candidate[KVA_PATH_CAPACITY];
        int count;

        if (length == 0u)
            count = snprintf(candidate, sizeof candidate, "./%s", name);
        else
            count = snprintf(candidate, sizeof candidate, "%.*s/%s",
                             (int)length, cursor, name);
        if (count > 0 && (size_t)count < sizeof candidate &&
            executable_file(candidate))
            return copy_text(destination, capacity, candidate);
        if (end == NULL) break;
        cursor = end + 1;
    }
    return false;
}

static void resolve_daemon_path(char *destination, size_t capacity)
{
    const char *override = getenv("KILIX_VOICED");
    const char *source_home = getenv("GPU_TERMINAL_SOURCE_HOME");
    const char *candidates[4];
    char source_candidate[KVA_PATH_CAPACITY] = {0};
    char executable[KVA_PATH_CAPACITY] = {0};
    char sibling_candidate[KVA_PATH_CAPACITY] = {0};
    ssize_t count;
    size_t index;

    destination[0] = '\0';
    if (override != NULL && executable_file(override)) {
        (void)copy_text(destination, capacity, override);
        return;
    }
    if (find_on_path("kilix-voiced", destination, capacity)) return;
    if (source_home != NULL) {
        (void)snprintf(source_candidate, sizeof source_candidate,
                       "%s/kilix-apps/kilix-voice/kilix-voiced",
                       source_home);
    }
    count = readlink("/proc/self/exe", executable, sizeof executable - 1u);
    if (count >= 0) {
        char *slash;
        executable[(size_t)count] = '\0';
        slash = strrchr(executable, '/');
        if (slash != NULL) {
            static const char suffix[] = "/../../kilix-voice/kilix-voiced";
            size_t executable_length;
            *slash = '\0';
            executable_length = strlen(executable);
            if (executable_length + sizeof suffix <=
                sizeof sibling_candidate) {
                (void)memcpy(sibling_candidate, executable,
                             executable_length);
                (void)memcpy(sibling_candidate + executable_length, suffix,
                             sizeof suffix);
            }
        }
    }
    candidates[0] = source_candidate;
    candidates[1] = sibling_candidate;
    candidates[2] = "../kilix-voice/kilix-voiced";
    candidates[3] = "/usr/local/bin/kilix-voiced";
    for (index = 0u; index < sizeof candidates / sizeof candidates[0]; ++index)
        if (executable_file(candidates[index])) {
            (void)copy_text(destination, capacity, candidates[index]);
            return;
        }
}

static bool join_path(char *destination, size_t capacity, const char *root,
                      const char *suffix)
{
    const int count = snprintf(destination, capacity, "%s/%s", root, suffix);
    return count > 0 && (size_t)count < capacity;
}

static bool resolve_socket_path(char *destination, size_t capacity)
{
    const char *session_home = getenv("KILIX_SESSION_HOME");
    const char *storage_home = getenv("KILIX_STORAGE_HOME");
    const char *terminal_home = getenv("GPU_TERMINAL_HOME");
    const char *user_home = getenv("HOME");
    char root[KVA_PATH_CAPACITY];

    if (session_home != NULL && session_home[0] != '\0')
        return join_path(destination, capacity, session_home,
                         "voice/control.sock");
    if (storage_home != NULL && storage_home[0] != '\0')
        return join_path(destination, capacity, storage_home,
                         "session/voice/control.sock");
    if (terminal_home != NULL && terminal_home[0] != '\0')
        return join_path(destination, capacity, terminal_home,
                         "kilix/session/voice/control.sock");
    if (user_home == NULL || user_home[0] == '\0') return false;
    if (!join_path(root, sizeof root, user_home, ".local/gpu_terminal"))
        return false;
    return join_path(destination, capacity, root,
                     "kilix/session/voice/control.sock");
}

static bool safe_token(const char *value, bool allow_auto)
{
    size_t index;
    const size_t length = value != NULL ? strlen(value) : 0u;

    if (length == 0u || length >= KVA_PROVIDER_CAPACITY) return false;
    if (allow_auto && strcmp(value, "auto") == 0) return true;
    for (index = 0u; index < length; ++index) {
        const unsigned char byte = (unsigned char)value[index];
        if (!isalnum(byte) && byte != '_' && byte != '-' && byte != '+' &&
            byte != '.')
            return false;
    }
    return true;
}

static int poll_descriptor(int descriptor, short events, int timeout_ms)
{
    struct pollfd poll_fd = {descriptor, events, 0};
    int result;

    do {
        result = poll(&poll_fd, 1u, timeout_ms);
    } while (result < 0 && errno == EINTR);
    if (result <= 0) return result;
    if ((poll_fd.revents & (POLLERR | POLLNVAL | POLLHUP)) != 0 &&
        (poll_fd.revents & events) == 0)
        return -1;
    return (poll_fd.revents & events) != 0 ? 1 : 0;
}

static exchange_result exchange_packet(const char *socket_path,
                                       const char *request, char *reply,
                                       size_t reply_capacity)
{
    struct sockaddr_un address = {0};
    int descriptor;
    int flags;
    int connected;
    ssize_t count;
    const size_t path_length = strlen(socket_path);
    const size_t request_length = strlen(request);

    if (path_length + 1u > sizeof address.sun_path ||
        request_length == 0u || request_length > SPEECH_REQUEST_CAPACITY)
        return EXCHANGE_IO_ERROR;
    descriptor = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    if (descriptor < 0) return EXCHANGE_IO_ERROR;
    flags = fcntl(descriptor, F_GETFL);
    if (flags >= 0) (void)fcntl(descriptor, F_SETFL, flags | O_NONBLOCK);
    address.sun_family = AF_UNIX;
    (void)memcpy(address.sun_path, socket_path, path_length + 1u);
    connected = connect(descriptor, (const struct sockaddr *)&address,
                        sizeof address);
    if (connected != 0 && errno == EINPROGRESS) {
        int socket_error = 0;
        socklen_t error_size = sizeof socket_error;
        if (poll_descriptor(descriptor, POLLOUT,
                            SPEECH_CONNECT_TIMEOUT_MS) != 1 ||
            getsockopt(descriptor, SOL_SOCKET, SO_ERROR, &socket_error,
                       &error_size) != 0 || socket_error != 0) {
            (void)close(descriptor);
            return EXCHANGE_UNAVAILABLE;
        }
    } else if (connected != 0) {
        const int saved = errno;
        (void)close(descriptor);
        return saved == ENOENT || saved == ECONNREFUSED || saved == ENOTSOCK
                   ? EXCHANGE_UNAVAILABLE
                   : EXCHANGE_IO_ERROR;
    }
    if (flags >= 0) (void)fcntl(descriptor, F_SETFL, flags);
    do {
        count = send(descriptor, request, request_length, MSG_NOSIGNAL);
    } while (count < 0 && errno == EINTR);
    if (count < 0 || (size_t)count != request_length) {
        (void)close(descriptor);
        return EXCHANGE_IO_ERROR;
    }
    if (poll_descriptor(descriptor, POLLIN, SPEECH_REPLY_TIMEOUT_MS) != 1) {
        (void)close(descriptor);
        return EXCHANGE_IO_ERROR;
    }
    do {
        count = recv(descriptor, reply, reply_capacity - 1u, 0);
    } while (count < 0 && errno == EINTR);
    (void)close(descriptor);
    if (count <= 0) return EXCHANGE_BAD_REPLY;
    reply[(size_t)count] = '\0';
    return EXCHANGE_OK;
}

static const char *json_key(const char *document, const char *key)
{
    char needle[96];
    int count;
    const char *found;

    count = snprintf(needle, sizeof needle, "\"%s\"", key);
    if (count <= 0 || (size_t)count >= sizeof needle) return NULL;
    found = strstr(document, needle);
    if (found == NULL) return NULL;
    found += (size_t)count;
    while (*found != '\0' && isspace((unsigned char)*found)) ++found;
    if (*found++ != ':') return NULL;
    while (*found != '\0' && isspace((unsigned char)*found)) ++found;
    return found;
}

static bool json_boolean(const char *document, const char *key, bool *value)
{
    const char *position = json_key(document, key);
    if (position == NULL) return false;
    if (strncmp(position, "true", 4u) == 0) {
        *value = true;
        return true;
    }
    if (strncmp(position, "false", 5u) == 0) {
        *value = false;
        return true;
    }
    return false;
}

static bool json_tts_available(const char *document, bool *available)
{
    const char *tts = json_key(document, "tts");
    const char *end;
    const char *field;

    if (tts == NULL || *tts != '{') return false;
    end = strchr(tts, '}');
    field = json_key(tts, "available");
    if (end == NULL || field == NULL || field >= end) return false;
    if (strncmp(field, "true", 4u) == 0) {
        *available = true;
        return true;
    }
    if (strncmp(field, "false", 5u) == 0) {
        *available = false;
        return true;
    }
    return false;
}

static void status_set(kva_speech *speech, const char *message)
{
    (void)snprintf(speech->status, sizeof speech->status, "%s", message);
}

static bool spawn_daemon(const kva_speech *speech)
{
    pid_t child;

    if (!executable_file(speech->daemon_path)) return false;
    child = fork();
    if (child < 0) return false;
    if (child == 0) {
        const int null_fd = open("/dev/null", O_RDWR);
        (void)setsid();
        if (null_fd >= 0) {
            (void)dup2(null_fd, STDIN_FILENO);
            (void)dup2(null_fd, STDOUT_FILENO);
            (void)dup2(null_fd, STDERR_FILENO);
            if (null_fd > STDERR_FILENO) (void)close(null_fd);
        }
        execl(speech->daemon_path, speech->daemon_path, (char *)NULL);
        _exit(127);
    }
    return true;
}

static bool daemon_ready(kva_speech *speech)
{
    static const char status_request[] =
        "{\"op\":\"status\",\"id\":\"kilix-avatar-start\"}\n";
    char reply[SPEECH_REPLY_CAPACITY];
    const uint64_t deadline = kva_monotonic_ns() +
        (uint64_t)SPEECH_START_TIMEOUT_MS * UINT64_C(1000000);

    if (exchange_packet(speech->socket_path, status_request, reply,
                        sizeof reply) == EXCHANGE_OK)
        return true;
    if (!spawn_daemon(speech)) return false;
    while (kva_monotonic_ns() < deadline) {
        struct timespec wait = {0, 100000000};
        (void)nanosleep(&wait, NULL);
        if (exchange_packet(speech->socket_path, status_request, reply,
                            sizeof reply) == EXCHANGE_OK)
            return true;
    }
    return false;
}

static bool append_json_escaped(char *destination, size_t capacity,
                                size_t *used, const char *text)
{
    size_t index;

    for (index = 0u; text[index] != '\0'; ++index) {
        const unsigned char byte = (unsigned char)text[index];
        const char *escape = NULL;
        char unicode_escape[7];
        size_t count;

        if (byte == '"') escape = "\\\"";
        else if (byte == '\\') escape = "\\\\";
        else if (byte == '\n') escape = "\\n";
        else if (byte == '\r') escape = "\\r";
        else if (byte == '\t') escape = "\\t";
        else if (byte < 0x20u) {
            (void)snprintf(unicode_escape, sizeof unicode_escape,
                           "\\u%04x", (unsigned int)byte);
            escape = unicode_escape;
        }
        if (escape != NULL) {
            count = strlen(escape);
            if (*used + count >= capacity) return false;
            (void)memcpy(destination + *used, escape, count);
            *used += count;
        } else {
            if (*used + 1u >= capacity) return false;
            destination[(*used)++] = (char)byte;
        }
    }
    destination[*used] = '\0';
    return true;
}

static bool build_speak_request(const kva_speech *speech, const char *text,
                                char *request, size_t capacity)
{
    size_t used;
    int count;

    count = snprintf(request, capacity,
                     "{\"op\":\"speak\",\"id\":\"kilix-avatar\","
                     "\"text\":\"");
    if (count <= 0 || (size_t)count >= capacity) return false;
    used = (size_t)count;
    if (!append_json_escaped(request, capacity, &used, text)) return false;
    if (used + 2u >= capacity) return false;
    request[used++] = '"';
    if (strcmp(speech->provider, "auto") != 0) {
        count = snprintf(request + used, capacity - used,
                         ",\"model\":\"%s\"", speech->provider);
        if (count <= 0 || (size_t)count >= capacity - used) return false;
        used += (size_t)count;
    }
    if (speech->voice[0] != '\0') {
        count = snprintf(request + used, capacity - used,
                         ",\"voice\":\"%s\"", speech->voice);
        if (count <= 0 || (size_t)count >= capacity - used) return false;
        used += (size_t)count;
    }
    if (speech->rate > 0) {
        count = snprintf(request + used, capacity - used,
                         ",\"rate\":%d", speech->rate);
        if (count <= 0 || (size_t)count >= capacity - used) return false;
        used += (size_t)count;
    }
    if (used + 3u > capacity) return false;
    request[used++] = '}';
    request[used++] = '\n';
    request[used] = '\0';
    return true;
}

static void process_say(kva_speech *speech, const char *text)
{
    char request[SPEECH_REQUEST_CAPACITY];
    char reply[SPEECH_REPLY_CAPACITY];
    bool ok = false;
    exchange_result result;

    if (!build_speak_request(speech, text, request, sizeof request)) {
        (void)pthread_mutex_lock(&speech->mutex);
        status_set(speech, "speech text is too large for one local request");
        speech->speaking = false;
        speech->request_owned = false;
        (void)pthread_mutex_unlock(&speech->mutex);
        return;
    }
    if (!daemon_ready(speech)) {
        (void)pthread_mutex_lock(&speech->mutex);
        speech->daemon_available = false;
        speech->engine_available = false;
        speech->speaking = false;
        speech->request_owned = false;
        status_set(speech, speech->daemon_path[0] == '\0'
            ? "kilix-voiced is not installed; visual mode remains available"
            : "kilix-voiced did not start; visual mode remains available");
        (void)pthread_mutex_unlock(&speech->mutex);
        return;
    }
    result = exchange_packet(speech->socket_path, request, reply, sizeof reply);
    if (result == EXCHANGE_OK) (void)json_boolean(reply, "ok", &ok);
    (void)pthread_mutex_lock(&speech->mutex);
    speech->daemon_available = true;
    if (result != EXCHANGE_OK || !ok) {
        if (result == EXCHANGE_OK) {
            speech->speaking = false;
            speech->request_owned = false;
            status_set(speech, "kilix-voice refused the speech request");
        } else {
            /* The send may have reached the daemon before its acknowledgement
             * was lost. Retain ownership through the grace/status cycle so
             * Ctrl-X and shutdown still compensate the ambiguous request. */
            speech->request_owned = true;
            speech->saw_speaking = false;
            speech->speaking = true;
            speech->pending_visual_until_ns = kva_monotonic_ns() +
                (uint64_t)SPEECH_VISUAL_GRACE_MS * UINT64_C(1000000);
            status_set(speech,
                "speech acknowledgement lost - Ctrl-X confirms stop");
        }
    } else {
        speech->request_owned = true;
        speech->saw_speaking = false;
        speech->speaking = true;
        speech->pending_visual_until_ns = kva_monotonic_ns() +
            (uint64_t)SPEECH_VISUAL_GRACE_MS * UINT64_C(1000000);
        status_set(speech, "speech accepted");
    }
    if (speech->request_owned) {
        ++speech->utterance_id;
        speech->playback_started_ns = 0u;
        (void)copy_text(speech->active_text, sizeof speech->active_text, text);
    }
    (void)pthread_mutex_unlock(&speech->mutex);
}

static void process_stop(kva_speech *speech)
{
    static const char request[] =
        "{\"op\":\"stop-speech\",\"id\":\"kilix-avatar\"}\n";
    char reply[SPEECH_REPLY_CAPACITY];
    const exchange_result result = exchange_packet(
        speech->socket_path, request, reply, sizeof reply);

    (void)pthread_mutex_lock(&speech->mutex);
    speech->speaking = false;
    speech->request_owned = false;
    speech->saw_speaking = false;
    status_set(speech, result == EXCHANGE_OK ? "speech stopped"
                                             : "speech stop could not be confirmed");
    (void)pthread_mutex_unlock(&speech->mutex);
}

static void process_status(kva_speech *speech)
{
    static const char request[] =
        "{\"op\":\"status\",\"id\":\"kilix-avatar\"}\n";
    char reply[SPEECH_REPLY_CAPACITY];
    bool speaking = false;
    bool engine = false;
    bool owns;
    bool saw;
    uint64_t grace;
    const exchange_result result = exchange_packet(
        speech->socket_path, request, reply, sizeof reply);

    (void)pthread_mutex_lock(&speech->mutex);
    if (result != EXCHANGE_OK ||
        !json_boolean(reply, "speaking", &speaking)) {
        speech->daemon_available = false;
        if (speech->request_owned &&
            kva_monotonic_ns() >= speech->pending_visual_until_ns) {
            speech->speaking = false;
            speech->request_owned = false;
            status_set(speech, "voice daemon disappeared during speech");
        } else if (!speech->request_owned) {
            status_set(speech, speech->daemon_path[0] == '\0'
                ? "kilix-voiced not installed - visual mode available"
                : "voice daemon starts with the first speech request");
        }
        (void)pthread_mutex_unlock(&speech->mutex);
        return;
    }
    speech->daemon_available = true;
    if (json_tts_available(reply, &engine)) speech->engine_available = engine;
    owns = speech->request_owned;
    saw = speech->saw_speaking;
    grace = speech->pending_visual_until_ns;
    if (owns) {
        if (speaking) {
            if (!speech->saw_speaking) speech->playback_started_ns = kva_monotonic_ns();
            speech->saw_speaking = true;
            speech->speaking = true;
            status_set(speech, "speaking - estimated mouth timing");
        } else if (saw || kva_monotonic_ns() >= grace) {
            speech->speaking = false;
            speech->request_owned = false;
            status_set(speech, engine ? "voice ready" : "voice engine unavailable");
        }
    } else if (speech->status[0] == '\0' ||
               strcmp(speech->status, "checking local voice") == 0) {
        status_set(speech, engine ? "voice ready" : "voice engine unavailable");
    }
    (void)pthread_mutex_unlock(&speech->mutex);
}

static void realtime_after_ms(struct timespec *deadline, long milliseconds)
{
    (void)clock_gettime(CLOCK_REALTIME, deadline);
    deadline->tv_nsec += milliseconds * 1000000L;
    while (deadline->tv_nsec >= 1000000000L) {
        ++deadline->tv_sec;
        deadline->tv_nsec -= 1000000000L;
    }
}

static void *speech_worker(void *opaque)
{
    kva_speech *speech = opaque;
    unsigned int idle_polls = 10u;

    for (;;) {
        kva_speech_command command;
        char text[KVA_TEXT_CAPACITY + 1u];
        bool quit;
        struct timespec deadline;

        text[0] = '\0';
        (void)pthread_mutex_lock(&speech->mutex);
        if (speech->command == KVA_SPEECH_COMMAND_NONE && !speech->quit) {
            realtime_after_ms(&deadline, 100L);
            (void)pthread_cond_timedwait(&speech->condition, &speech->mutex,
                                         &deadline);
        }
        command = speech->command;
        speech->command = KVA_SPEECH_COMMAND_NONE;
        if (command == KVA_SPEECH_COMMAND_SAY)
            (void)copy_text(text, sizeof text, speech->pending_text);
        quit = speech->quit;
        (void)pthread_mutex_unlock(&speech->mutex);

        if (command == KVA_SPEECH_COMMAND_SAY) {
            process_say(speech, text);
            idle_polls = 0u;
        } else if (command == KVA_SPEECH_COMMAND_STOP) {
            process_stop(speech);
            idle_polls = 0u;
        }
        (void)pthread_mutex_lock(&speech->mutex);
        {
            const bool owned = speech->request_owned;
            (void)pthread_mutex_unlock(&speech->mutex);
            if (owned || idle_polls >= 10u) {
                process_status(speech);
                idle_polls = 0u;
            } else {
                ++idle_polls;
            }
        }
        if (quit) break;
    }
    return NULL;
}

bool kva_speech_init(kva_speech *speech, const char *provider,
                     const char *voice, int rate, bool silent,
                     char *error, size_t error_capacity)
{
    const char *selected_provider = provider != NULL ? provider : "auto";

    if (speech == NULL || error == NULL || error_capacity == 0u) return false;
    *speech = (kva_speech){0};
    error[0] = '\0';
    if (!safe_token(selected_provider, true)) {
        (void)snprintf(error, error_capacity, "invalid provider token");
        return false;
    }
    if (voice != NULL && voice[0] != '\0' && !safe_token(voice, false)) {
        (void)snprintf(error, error_capacity, "invalid voice token");
        return false;
    }
    if (rate != 0 && rate != 120 && rate != 150 && rate != 170 &&
        rate != 200 && rate != 240) {
        (void)snprintf(error, error_capacity,
                       "rate must be one of 120, 150, 170, 200 or 240");
        return false;
    }
    if (!copy_text(speech->provider, sizeof speech->provider,
                   selected_provider) ||
        (voice != NULL && !copy_text(speech->voice, sizeof speech->voice,
                                     voice))) {
        (void)snprintf(error, error_capacity, "voice option is too long");
        return false;
    }
    speech->rate = rate;
    speech->silent = silent;
    if (pthread_mutex_init(&speech->mutex, NULL) != 0) {
        (void)snprintf(error, error_capacity, "cannot initialize voice mutex");
        return false;
    }
    if (pthread_cond_init(&speech->condition, NULL) != 0) {
        (void)pthread_mutex_destroy(&speech->mutex);
        (void)snprintf(error, error_capacity, "cannot initialize voice condition");
        return false;
    }
    if (!resolve_socket_path(speech->socket_path,
                             sizeof speech->socket_path)) {
        (void)pthread_cond_destroy(&speech->condition);
        (void)pthread_mutex_destroy(&speech->mutex);
        (void)snprintf(error, error_capacity, "cannot resolve voice socket path");
        return false;
    }
    resolve_daemon_path(speech->daemon_path, sizeof speech->daemon_path);
    status_set(speech, silent ? "silent mode" : "checking local voice");
    if (silent) return true;
    if (pthread_create(&speech->thread, NULL, speech_worker, speech) != 0) {
        (void)pthread_cond_destroy(&speech->condition);
        (void)pthread_mutex_destroy(&speech->mutex);
        (void)snprintf(error, error_capacity, "cannot start voice worker");
        return false;
    }
    speech->thread_started = true;
    return true;
}

void kva_speech_destroy(kva_speech *speech, bool stop_owned_speech)
{
    if (speech == NULL) return;
    if (speech->thread_started) {
        (void)pthread_mutex_lock(&speech->mutex);
        if (stop_owned_speech && speech->request_owned)
            speech->command = KVA_SPEECH_COMMAND_STOP;
        speech->quit = true;
        (void)pthread_cond_signal(&speech->condition);
        (void)pthread_mutex_unlock(&speech->mutex);
        (void)pthread_join(speech->thread, NULL);
    }
    (void)pthread_cond_destroy(&speech->condition);
    (void)pthread_mutex_destroy(&speech->mutex);
    *speech = (kva_speech){0};
}

bool kva_speech_say(kva_speech *speech, const char *text)
{
    size_t length;

    if (speech == NULL || text == NULL || speech->silent ||
        !speech->thread_started)
        return false;
    length = strlen(text);
    if (length == 0u || length > KVA_TEXT_CAPACITY ||
        !kva_utf8_validate(text, length))
        return false;
    (void)pthread_mutex_lock(&speech->mutex);
    (void)memcpy(speech->pending_text, text, length + 1u);
    speech->command = KVA_SPEECH_COMMAND_SAY;
    status_set(speech, "sending speech to kilix-voice");
    (void)pthread_cond_signal(&speech->condition);
    (void)pthread_mutex_unlock(&speech->mutex);
    return true;
}

void kva_speech_stop(kva_speech *speech)
{
    if (speech == NULL || speech->silent || !speech->thread_started) return;
    (void)pthread_mutex_lock(&speech->mutex);
    speech->command = KVA_SPEECH_COMMAND_STOP;
    status_set(speech, "stopping speech");
    (void)pthread_cond_signal(&speech->condition);
    (void)pthread_mutex_unlock(&speech->mutex);
}

void kva_speech_snapshot_read(kva_speech *speech,
                              kva_speech_snapshot *snapshot)
{
    if (snapshot == NULL) return;
    *snapshot = (kva_speech_snapshot){0};
    snapshot->coarse_sync = true;
    if (speech == NULL) {
        (void)snprintf(snapshot->status, sizeof snapshot->status,
                       "visual mode");
        return;
    }
    (void)pthread_mutex_lock(&speech->mutex);
    snapshot->daemon_available = speech->daemon_available;
    snapshot->engine_available = speech->engine_available;
    snapshot->speaking = speech->speaking && speech->saw_speaking;
    snapshot->utterance_id = speech->utterance_id;
    snapshot->playback_started_ns = speech->playback_started_ns;
    (void)copy_text(snapshot->text, sizeof snapshot->text, speech->active_text);
    snapshot->request_owned = speech->request_owned;
    (void)copy_text(snapshot->status, sizeof snapshot->status, speech->status);
    (void)pthread_mutex_unlock(&speech->mutex);
}
