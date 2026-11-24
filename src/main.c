#include "avatar_internal.h"
#include "chat.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void usage(FILE *stream)
{
    (void)fputs(
        "usage: kilix-avatar [OPTIONS]\n"
        "\n"
        "Speak locally through kilix-voice while animating Kilix.\n"
        "\n"
        "  --chat                  interactive conversation with a local model\n"
        "  --ollama URL            explicitly use a loopback Ollama server\n"
        "  --managed-ollama        use admitted Kilix Ollama client instead\n"
        "  --model NAME            select an installed model; never downloads\n"
        "                          (default chat uses local Ollama and may pull Qwen3 0.6B)\n"
        "  --model-file PATH       installed GGUF for --model qwen-0.8b-no-loop-02,\n"
        "                          served by kilix-llm (default: kilix-llm's store)\n"
        "                          or for --model d3llm-llada, a text diffusion model\n"
        "                          served by kilix-chat (default: the puzzllm\n"
        "                          diffusion folder)\n"
        "  --conversation NAME     opt in to a private saved conversation\n"
        "                          (chat is temporary by default)\n"
        "  --say TEXT              speak TEXT, or submit it in chat mode\n"
        "  --stdin                 read the initial speech text from stdin\n"
        "  --emotion NAME          neutral, joy, excitement, concern, sadness,\n"
        "                          determination, surprise or thoughtful\n"
        "  --provider ID           TTS model/provider ID (default: system voice)\n"
        "  --voice NAME            provider voice token\n"
        "  --rate WPM              120, 150, 170, 200 or 240\n"
        "  --reduced-motion        disable bob, sparks and elastic motion\n"
        "  --no-motion             keep only speech mouth changes\n"
        "  --silent                animate without opening an audio sink\n"
        "  --demo                  speak the built-in introduction and cycle moods\n"
        "  --duration SECONDS      exit interactive/demo mode after SECONDS\n"
        "  --assets DIRECTORY      override the runtime Kilix art directory\n"
        "  --character ID          accepts only legend.kilix in this release\n"
        "\n"
        "Deterministic rendering:\n"
        "  --headless-frame FILE   write one P6 PPM frame and exit\n"
        "  --frame-at SECONDS      advance the fixed simulation before that frame\n"
        "  --speaking              use an active mouth in the headless frame\n"
        "  --width PIXELS          headless width (default: 960)\n"
        "  --height PIXELS         headless height (default: 720)\n"
        "  --seed INTEGER          deterministic animation seed\n"
        "\n"
        "  -h, --help              show this help\n"
        "  --version               show the version\n",
        stream);
}

static bool parse_long(const char *text, long minimum, long maximum,
                       long *value)
{
    char *end = NULL;
    long parsed;

    errno = 0;
    parsed = strtol(text, &end, 10);
    if (errno != 0 || end == text || *end != '\0' || parsed < minimum ||
        parsed > maximum)
        return false;
    *value = parsed;
    return true;
}

static bool parse_double_value(const char *text, double minimum,
                               double maximum, double *value)
{
    char *end = NULL;
    double parsed;

    errno = 0;
    parsed = strtod(text, &end);
    if (errno != 0 || end == text || *end != '\0' || !isfinite(parsed) || parsed < minimum ||
        parsed > maximum)
        return false;
    *value = parsed;
    return true;
}

static bool read_standard_input(char *buffer, size_t capacity)
{
    size_t used = 0u;
    int extra = EOF;

    while (used + 1u < capacity) {
        const size_t count = fread(buffer + used, 1u, capacity - used - 1u,
                                   stdin);
        used += count;
        if (count == 0u) break;
    }
    if (ferror(stdin)) return false;
    if (used + 1u == capacity) {
        extra = fgetc(stdin);
        if (extra != EOF || ferror(stdin)) return false;
    }
    buffer[used] = '\0';
    return used > 0u && memchr(buffer, 0, used) == NULL && kva_utf8_validate(buffer, used);
}

/* Model ids the chat helper serves through an owned kilix-llm or kilix-chat child. */
static bool kilix_llm_model(const char *model)
{
    return model != NULL && (strcmp(model, "qwen-0.8b-no-loop-02") == 0 ||
                             strcmp(model, "d3llm-llada") == 0);
}

static int option_value(int argc, char **argv, int *index, const char **value)
{
    if (*index + 1 >= argc) {
        (void)fprintf(stderr, "kilix-avatar: %s needs a value\n", argv[*index]);
        return 2;
    }
    *value = argv[++(*index)];
    return 0;
}

int main(int argc, char **argv)
{
    kva_app_config config = {
        .emotion = KVA_EMOTION_NEUTRAL,
        .motion_mode = KVA_MOTION_FULL,
        .provider = "auto",
        .terminal_fd = STDIN_FILENO,
        .rate = 0,
        .headless_width = 960,
        .headless_height = 720,
        .seed = UINT64_C(0x4b696c6978417661)
    };
    char stdin_text[KVA_TEXT_CAPACITY + 1u];
    bool use_stdin = false;
    bool seed_supplied = false;
    int index;

    for (index = 1; index < argc; ++index) {
        const char *argument = argv[index];
        const char *value;
        long number;

        if (strcmp(argument, "-h") == 0 || strcmp(argument, "--help") == 0) {
            usage(stdout);
            return 0;
        }
        if (strcmp(argument, "--version") == 0) {
            (void)printf("kilix-avatar %s\n", KVA_VERSION_STRING);
            return 0;
        }
        if (strcmp(argument, "--chat") == 0) {
            config.chat = true;
        } else if (strcmp(argument, "--ollama") == 0) {
            if (option_value(argc, argv, &index, &config.ollama) != 0) return 2;
        } else if (strcmp(argument, "--managed-ollama") == 0) {
            config.managed_ollama = true;
        } else if (strcmp(argument, "--model") == 0) {
            if (option_value(argc, argv, &index, &config.model) != 0) return 2;
        } else if (strcmp(argument, "--model-file") == 0) {
            if (option_value(argc, argv, &index, &config.model_file) != 0) return 2;
        } else if (strcmp(argument, "--conversation") == 0) {
            if (option_value(argc, argv, &index, &config.conversation) != 0) return 2;
        } else if (strcmp(argument, "--say") == 0) {
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (use_stdin || config.initial_text != NULL) {
                (void)fputs("kilix-avatar: choose one of --say or --stdin\n",
                            stderr);
                return 2;
            }
            config.initial_text = value;
        } else if (strcmp(argument, "--stdin") == 0) {
            if (config.initial_text != NULL || use_stdin) {
                (void)fputs("kilix-avatar: choose one of --say or --stdin\n",
                            stderr);
                return 2;
            }
            use_stdin = true;
        } else if (strcmp(argument, "--emotion") == 0) {
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (!kva_emotion_parse(value, &config.emotion)) {
                (void)fprintf(stderr, "kilix-avatar: unknown emotion %s\n", value);
                return 2;
            }
        } else if (strcmp(argument, "--provider") == 0) {
            if (option_value(argc, argv, &index, &config.provider) != 0) return 2;
        } else if (strcmp(argument, "--voice") == 0) {
            if (option_value(argc, argv, &index, &config.voice) != 0) return 2;
        } else if (strcmp(argument, "--rate") == 0) {
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (!parse_long(value, 1, 1000, &number)) {
                (void)fputs("kilix-avatar: invalid --rate\n", stderr);
                return 2;
            }
            config.rate = (int)number;
        } else if (strcmp(argument, "--reduced-motion") == 0) {
            config.motion_mode = KVA_MOTION_REDUCED;
        } else if (strcmp(argument, "--no-motion") == 0) {
            config.motion_mode = KVA_MOTION_NONE;
        } else if (strcmp(argument, "--silent") == 0) {
            config.silent = true;
        } else if (strcmp(argument, "--demo") == 0) {
            config.demo = true;
        } else if (strcmp(argument, "--speaking") == 0) {
            config.initial_speaking = true;
        } else if (strcmp(argument, "--assets") == 0) {
            if (option_value(argc, argv, &index, &config.asset_root) != 0) return 2;
        } else if (strcmp(argument, "--headless-frame") == 0) {
            if (option_value(argc, argv, &index, &config.headless_output) != 0)
                return 2;
        } else if (strcmp(argument, "--frame-at") == 0) {
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (!parse_double_value(value, 0.0, 86400.0,
                                    &config.headless_time)) {
                (void)fputs("kilix-avatar: invalid --frame-at\n", stderr);
                return 2;
            }
        } else if (strcmp(argument, "--duration") == 0) {
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (!parse_double_value(value, 0.05, 86400.0, &config.duration)) {
                (void)fputs("kilix-avatar: invalid --duration\n", stderr);
                return 2;
            }
        } else if (strcmp(argument, "--width") == 0 ||
                   strcmp(argument, "--height") == 0) {
            const bool width = strcmp(argument, "--width") == 0;
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (!parse_long(value, 320, 4096, &number)) {
                (void)fprintf(stderr, "kilix-avatar: invalid %s\n", argument);
                return 2;
            }
            if (width) config.headless_width = (int)number;
            else config.headless_height = (int)number;
        } else if (strcmp(argument, "--seed") == 0) {
            char *end = NULL;
            uintmax_t parsed;
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            errno = 0;
            parsed = strtoumax(value, &end, 0);
            if (errno != 0 || end == value || *end != '\0') {
                (void)fputs("kilix-avatar: invalid --seed\n", stderr);
                return 2;
            }
            config.seed = (uint64_t)parsed;
            seed_supplied = true;
        } else if (strcmp(argument, "--character") == 0) {
            if (option_value(argc, argv, &index, &value) != 0) return 2;
            if (strcmp(value, "legend.kilix") != 0) {
                (void)fputs("kilix-avatar: this release contains only "
                            "legend.kilix\n", stderr);
                return 2;
            }
        } else {
            (void)fprintf(stderr, "kilix-avatar: unknown option %s\n", argument);
            usage(stderr);
            return 2;
        }
    }
    if (!config.chat && (config.ollama != NULL || config.managed_ollama || config.model != NULL ||
                         config.model_file != NULL || config.conversation != NULL)) {
        (void)fputs("kilix-avatar: model and backend options require --chat\n", stderr);
        return 2;
    }
    if (config.ollama != NULL && config.managed_ollama) {
        (void)fputs("kilix-avatar: choose either --ollama or --managed-ollama\n", stderr);
        return 2;
    }
    if (config.model_file != NULL &&
        (config.ollama != NULL || config.managed_ollama || !kilix_llm_model(config.model))) {
        (void)fputs("kilix-avatar: --model-file requires --model qwen-0.8b-no-loop-02 "
                    "or d3llm-llada, without --ollama or --managed-ollama\n", stderr);
        return 2;
    }
    if (config.chat && config.demo) {
        (void)fputs("kilix-avatar: --chat and --demo are separate modes\n", stderr);
        return 2;
    }
    if (use_stdin) {
        if (!read_standard_input(stdin_text, sizeof stdin_text)) {
            (void)fputs("kilix-avatar: stdin must be 1-4096 bytes of UTF-8\n",
                        stderr);
            return 2;
        }
        config.initial_text = stdin_text;
    }
    if (config.headless_output == NULL &&
        (config.headless_time != 0.0 || config.initial_speaking)) {
        (void)fputs("kilix-avatar: --frame-at and --speaking require "
                    "--headless-frame\n", stderr);
        return 2;
    }
    if (config.headless_output == NULL && !seed_supplied)
        config.seed = kva_monotonic_ns() ^ (uint64_t)getpid();
    if (config.headless_output == NULL && !isatty(config.terminal_fd)) {
        config.terminal_fd = open("/dev/tty", O_RDWR | O_CLOEXEC);
        if (config.terminal_fd < 0) {
            (void)fputs("kilix-avatar: visual mode needs a controlling terminal; use --headless-frame for offline rendering\n", stderr);
            return EXIT_FAILURE;
        }
    }
    {
        const int result = config.chat ? kva_chat_run(&config, argv[0]) :
            config.headless_output != NULL ? kva_headless_run(&config, argv[0]) :
            kva_app_run(&config, argv[0]);
        if (config.terminal_fd != STDIN_FILENO) (void)close(config.terminal_fd);
        return result;
    }
}
