#include "avatar_internal.h"

#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum {
    KVA_ART_CANVAS = 1024,
    KVA_ART_TARGET_X = 72,
    KVA_ART_TARGET_Y = 64,
    KVA_ART_TARGET_W = 880,
    KVA_ART_TARGET_H = 846
};

static const char *const emotion_files[KVA_EMOTION_COUNT] = {
    "emotions/neutral.png", "emotions/joy.png",
    "emotions/excitement.png", "emotions/concern.png",
    "emotions/sadness.png", "emotions/determination.png",
    "emotions/surprise.png", "emotions/thoughtful.png"
};

static const char *const viseme_files[KVA_VISEME_COUNT] = {
    "visemes/rest.png", "visemes/closed-mbp.png",
    "visemes/open-ah.png", "visemes/wide-ei.png",
    "visemes/round-ouwq.png", "visemes/teeth-fv.png",
    "visemes/tongue-lth.png"
};

static const char *const eye_files[KVA_EYE_COUNT] = {
    "eyes/open.png", "eyes/soft-half.png", "eyes/closed.png",
    "eyes/gaze-left.png", "eyes/gaze-right.png"
};

static const char *const ear_files[KVA_EAR_COUNT] = {
    "motion/ears-relaxed.png", "motion/ears-perked.png",
    "motion/ears-back.png", "motion/ear-cock-left.png",
    "motion/ear-cock-right.png"
};

static const char *const forelock_files[KVA_FORELOCK_COUNT] = {
    "motion/forelock-low.png", "motion/forelock-medium.png",
    "motion/forelock-high.png", "motion/forelock-left.png",
    "motion/forelock-right.png"
};

static bool regular_file(const char *path)
{
    struct stat information;

    return path != NULL && stat(path, &information) == 0 &&
           S_ISREG(information.st_mode);
}

static bool root_is_valid(const char *root)
{
    char candidate[KVA_PATH_CAPACITY];
    const int count = snprintf(candidate, sizeof candidate,
                               "%s/emotions/neutral.png", root);

    return count > 0 && (size_t)count < sizeof candidate &&
           regular_file(candidate);
}

static bool copy_real_root(const char *candidate, char *destination,
                           size_t capacity)
{
    char resolved[KVA_PATH_CAPACITY];
    const char *source = candidate;
    size_t length;

    if (!root_is_valid(candidate)) return false;
    if (realpath(candidate, resolved) != NULL) source = resolved;
    length = strlen(source);
    if (length + 1u > capacity) return false;
    (void)memcpy(destination, source, length + 1u);
    return true;
}

static bool try_project_root(const char *project, char *destination,
                             size_t capacity)
{
    char candidate[KVA_PATH_CAPACITY];
    const int count = snprintf(candidate, sizeof candidate,
        "%s/assets/art/runtime/kilix", project);

    return count > 0 && (size_t)count < sizeof candidate &&
           copy_real_root(candidate, destination, capacity);
}

static bool executable_directory(const char *argv0, char *destination,
                                 size_t capacity)
{
    char executable[KVA_PATH_CAPACITY];
    ssize_t count = readlink("/proc/self/exe", executable,
                             sizeof executable - 1u);
    char *slash;
    size_t length;

    if (count >= 0) {
        executable[(size_t)count] = '\0';
    } else if (argv0 != NULL && strchr(argv0, '/') != NULL) {
        length = strlen(argv0);
        if (length + 1u > sizeof executable) return false;
        (void)memcpy(executable, argv0, length + 1u);
    } else {
        return false;
    }
    slash = strrchr(executable, '/');
    if (slash == NULL) return false;
    *slash = '\0';
    length = strlen(executable);
    if (length + 1u > capacity) return false;
    (void)memcpy(destination, executable, length + 1u);
    return true;
}

bool kva_art_find_root(const char *override_root, const char *argv0,
                       char *destination, size_t capacity)
{
    const char *environment = getenv("KILIX_AVATAR_ASSETS");
    const char *source_home = getenv("GPU_TERMINAL_SOURCE_HOME");
    char executable_dir[KVA_PATH_CAPACITY];
    char candidate[KVA_PATH_CAPACITY];
    int count;

    if (destination == NULL || capacity == 0u) return false;
    destination[0] = '\0';
    if (override_root != NULL && override_root[0] != '\0') {
        if (copy_real_root(override_root, destination, capacity) ||
            try_project_root(override_root, destination, capacity))
            return true;
        return false;
    }
    if (environment != NULL && environment[0] != '\0') {
        if (copy_real_root(environment, destination, capacity) ||
            try_project_root(environment, destination, capacity))
            return true;
        return false;
    }
    if (try_project_root(".", destination, capacity)) return true;
    if (source_home != NULL && source_home[0] != '\0') {
        count = snprintf(candidate, sizeof candidate,
                         "%s/kilix-apps/kilix-avatar", source_home);
        if (count > 0 && (size_t)count < sizeof candidate &&
            try_project_root(candidate, destination, capacity))
            return true;
    }
    if (!executable_directory(argv0, executable_dir, sizeof executable_dir))
        return false;
    count = snprintf(candidate, sizeof candidate, "%s/..", executable_dir);
    if (count > 0 && (size_t)count < sizeof candidate &&
        try_project_root(candidate, destination, capacity))
        return true;
    count = snprintf(candidate, sizeof candidate,
                     "%s/../share/kilix-avatar/art/runtime/kilix",
                     executable_dir);
    return count > 0 && (size_t)count < sizeof candidate &&
           copy_real_root(candidate, destination, capacity);
}

static bool alpha_bounds(const kilix_asset_image *image, uint32_t *left,
                         uint32_t *top, uint32_t *right, uint32_t *bottom)
{
    uint32_t x;
    uint32_t y;
    bool found = false;

    *left = image->width;
    *top = image->height;
    *right = 0u;
    *bottom = 0u;
    for (y = 0u; y < image->height; ++y) {
        const uint8_t *row = image->pixels + (size_t)y * image->stride;
        for (x = 0u; x < image->width; ++x) {
            if (row[(size_t)x * 4u + 3u] < 8u) continue;
            if (x < *left) *left = x;
            if (y < *top) *top = y;
            if (x + 1u > *right) *right = x + 1u;
            if (y + 1u > *bottom) *bottom = y + 1u;
            found = true;
        }
    }
    return found && *right > *left && *bottom > *top;
}

static uint32_t premultiplied_pixel(const uint8_t *rgba)
{
    const uint32_t alpha = rgba[3];
    const uint32_t red = ((uint32_t)rgba[0] * alpha + 127u) / 255u;
    const uint32_t green = ((uint32_t)rgba[1] * alpha + 127u) / 255u;
    const uint32_t blue = ((uint32_t)rgba[2] * alpha + 127u) / 255u;

    return (alpha << 24) | (red << 16) | (green << 8) | blue;
}

static bool normalize_image(kva_art_image *destination,
                            const kilix_asset_image *source)
{
    uint32_t left;
    uint32_t top;
    uint32_t right;
    uint32_t bottom;
    uint32_t y;
    uint32_t x;

    if (!alpha_bounds(source, &left, &top, &right, &bottom) ||
        !sr_canvas_init(&destination->canvas, KVA_ART_CANVAS,
                       KVA_ART_CANVAS))
        return false;
    for (y = 0u; y < KVA_ART_TARGET_H; ++y) {
        const uint32_t source_y = top +
            (uint32_t)((uint64_t)y * (uint64_t)(bottom - top) /
                       (uint64_t)KVA_ART_TARGET_H);
        for (x = 0u; x < KVA_ART_TARGET_W; ++x) {
            const uint32_t source_x = left +
                (uint32_t)((uint64_t)x * (uint64_t)(right - left) /
                           (uint64_t)KVA_ART_TARGET_W);
            const uint8_t *pixel = source->pixels +
                (size_t)source_y * source->stride + (size_t)source_x * 4u;
            destination->canvas.px[
                (size_t)(KVA_ART_TARGET_Y + (int)y) * KVA_ART_CANVAS +
                (size_t)(KVA_ART_TARGET_X + (int)x)] =
                premultiplied_pixel(pixel);
        }
    }
    return true;
}

static bool load_one(kva_art_image *destination, const char *root,
                     const char *relative_path, char *error,
                     size_t error_capacity)
{
    kilix_asset_image decoded = {0};
    kilix_asset_limits limits;
    kilix_asset_status status;
    char path[KVA_PATH_CAPACITY];
    int count;
    bool ok = false;

    count = snprintf(path, sizeof path, "%s/%s", root, relative_path);
    if (count <= 0 || (size_t)count >= sizeof path) {
        (void)snprintf(error, error_capacity, "asset path is too long: %s",
                       relative_path);
        return false;
    }
    kilix_asset_limits_init(&limits);
    limits.max_file_bytes = 8u * 1024u * 1024u;
    limits.max_image_bytes = 8u * 1024u * 1024u;
    limits.max_dimension = 2048u;
    status = kilix_asset_image_load_png(&decoded, path, &limits);
    if (status != KILIX_ASSET_OK) {
        (void)snprintf(error, error_capacity, "cannot load %s: %s",
                       relative_path, kilix_asset_status_string(status));
        goto done;
    }
    if (decoded.width != KVA_ART_CANVAS ||
        decoded.height != KVA_ART_CANVAS) {
        (void)snprintf(error, error_capacity,
                       "%s is %ux%u; runtime art must be 1024x1024",
                       relative_path, decoded.width, decoded.height);
        goto done;
    }
    if (!normalize_image(destination, &decoded)) {
        (void)snprintf(error, error_capacity,
                       "cannot normalize %s", relative_path);
        goto done;
    }
    ok = true;
done:
    kilix_asset_image_clear(&decoded);
    return ok;
}

static bool load_family(kva_art_image *images, size_t count,
                        const char *const *files, const char *root,
                        char *error, size_t error_capacity)
{
    size_t index;

    for (index = 0u; index < count; ++index)
        if (!load_one(&images[index], root, files[index], error,
                      error_capacity))
            return false;
    return true;
}

bool kva_art_pack_load(kva_art_pack *pack, const char *root,
                       char *error, size_t error_capacity)
{
    size_t root_length;

    if (error != NULL && error_capacity > 0u) error[0] = '\0';
    if (pack == NULL || root == NULL || error == NULL || error_capacity == 0u)
        return false;
    *pack = (kva_art_pack){0};
    root_length = strlen(root);
    if (root_length + 1u > sizeof pack->root) {
        (void)snprintf(error, error_capacity, "asset root is too long");
        return false;
    }
    (void)memcpy(pack->root, root, root_length + 1u);
    if (!load_family(pack->emotions, KVA_EMOTION_COUNT, emotion_files, root,
                     error, error_capacity) ||
        !load_family(pack->visemes, KVA_VISEME_COUNT, viseme_files, root,
                     error, error_capacity) ||
        !load_family(pack->eyes, KVA_EYE_COUNT, eye_files, root,
                     error, error_capacity) ||
        !load_family(pack->ears, KVA_EAR_COUNT, ear_files, root,
                     error, error_capacity) ||
        !load_family(pack->forelocks, KVA_FORELOCK_COUNT, forelock_files,
                     root, error, error_capacity)) {
        kva_art_pack_clear(pack);
        return false;
    }
    pack->decoded_bytes = (KVA_EMOTION_COUNT + KVA_VISEME_COUNT +
        KVA_EYE_COUNT + KVA_EAR_COUNT + KVA_FORELOCK_COUNT) *
        (size_t)KVA_ART_CANVAS * (size_t)KVA_ART_CANVAS * sizeof(uint32_t);
    pack->loaded = true;
    return true;
}

static void clear_family(kva_art_image *images, size_t count)
{
    size_t index;
    for (index = 0u; index < count; ++index)
        sr_canvas_free(&images[index].canvas);
}

void kva_art_pack_clear(kva_art_pack *pack)
{
    if (pack == NULL) return;
    clear_family(pack->emotions, KVA_EMOTION_COUNT);
    clear_family(pack->visemes, KVA_VISEME_COUNT);
    clear_family(pack->eyes, KVA_EYE_COUNT);
    clear_family(pack->ears, KVA_EAR_COUNT);
    clear_family(pack->forelocks, KVA_FORELOCK_COUNT);
    *pack = (kva_art_pack){0};
}
