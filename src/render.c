#include "avatar_internal.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "face_rig.h"

enum {
    ART_SIZE = 1024,
    SPRITE_BYTES_LIMIT = 16 * 1024 * 1024,
    MOUTH_FIRST = KVA_EMOTION_COUNT
};

typedef enum overlay_mask {
    OVERLAY_MOUTH = 0
} overlay_mask;

static float minimum_float(float left, float right)
{
    return left < right ? left : right;
}

static float clamp01(float value)
{
    if (value < 0.0f) return 0.0f;
    if (value > 1.0f) return 1.0f;
    return value;
}

static uint32_t mix_rgb(uint32_t first, uint32_t second, float amount)
{
    return sr_mix(first, second, clamp01(amount));
}

static uint32_t background_bottom(kva_emotion emotion)
{
    if (emotion == KVA_EMOTION_SADNESS || emotion == KVA_EMOTION_CONCERN) return 0x172039;
    if (emotion == KVA_EMOTION_JOY || emotion == KVA_EMOTION_EXCITEMENT) return 0x35151d;
    return 0x241322;
}

static void draw_background(sr_canvas *frame, const kva_state *state)
{
    uint32_t y;
    uint32_t top = 0x0e101c;
    const float phase = clamp01(state->emotion_mix);
    const float mix = phase * phase * (3.0f - 2.0f * phase);
    const uint32_t bottom = mix_rgb(background_bottom(state->previous_emotion),
        background_bottom(state->pose_emotion), mix);
    uint32_t glow;
    float energy = state->flame_energy;

    for (y = 0u; y < (uint32_t)frame->h; ++y) {
        const float amount = (float)y / (float)(frame->h > 1 ? frame->h - 1 : 1);
        const uint32_t color = mix_rgb(top, bottom, amount);
        size_t x;
        for (x = 0u; x < (size_t)frame->w; ++x)
            frame->px[(size_t)y * (size_t)frame->w + x] =
                UINT32_C(0xff000000) | color;
    }
    glow = mix_rgb(0xf04b23, 0xffb12b, energy);
    sr_fill_circle(frame, (float)frame->w * 0.5f,
                   (float)frame->h * 0.43f,
                   minimum_float((float)frame->w, (float)frame->h) * 0.33f,
                   glow, 0.055f + energy * 0.035f);
    sr_ring(frame, (float)frame->w * 0.5f, (float)frame->h * 0.43f,
            minimum_float((float)frame->w, (float)frame->h) * 0.285f,
            2.0f, 0xff8a26, 0.12f);
}

static void mask_bounds(overlay_mask mask, int *x0, int *y0,
                        int *x1, int *y1)
{
    (void)mask;
    *x0 = 330; *y0 = 704; *x1 = 694; *y1 = 875;
}

static float ellipse_feather(float x, float y, float center_x,
                             float center_y, float radius_x,
                             float radius_y, float inner)
{
    const float nx = (x - center_x) / radius_x;
    const float ny = (y - center_y) / radius_y;
    const float distance = sqrtf(nx * nx + ny * ny);

    if (distance >= 1.0f) return 0.0f;
    if (distance <= inner) return 1.0f;
    return (1.0f - distance) / (1.0f - inner);
}

static float overlay_coverage(overlay_mask mask, float x, float y)
{
    (void)mask;
    return ellipse_feather(x, y, 512.0f, 786.0f, 180.0f, 84.0f, 0.78f);
}

static void blend_premultiplied(uint32_t *destination, uint32_t source,
                                float opacity)
{
    const uint32_t source_alpha = source >> 24;
    const uint32_t effective_alpha = (uint32_t)(
        (float)source_alpha * clamp01(opacity) + 0.5f);
    const uint32_t inverse = 255u - effective_alpha;
    const uint32_t factor = source_alpha == 0u
        ? 0u
        : (effective_alpha * 255u + source_alpha / 2u) / source_alpha;
    const uint32_t destination_alpha = *destination >> 24;
    const uint32_t source_red = (source >> 16) & 0xffu;
    const uint32_t source_green = (source >> 8) & 0xffu;
    const uint32_t source_blue = source & 0xffu;
    const uint32_t destination_red = (*destination >> 16) & 0xffu;
    const uint32_t destination_green = (*destination >> 8) & 0xffu;
    const uint32_t destination_blue = *destination & 0xffu;
    const uint32_t out_alpha = effective_alpha +
        (destination_alpha * inverse + 127u) / 255u;
    const uint32_t out_red = (source_red * factor + 127u) / 255u +
        (destination_red * inverse + 127u) / 255u;
    const uint32_t out_green = (source_green * factor + 127u) / 255u +
        (destination_green * inverse + 127u) / 255u;
    const uint32_t out_blue = (source_blue * factor + 127u) / 255u +
        (destination_blue * inverse + 127u) / 255u;

    *destination = ((out_alpha > 255u ? 255u : out_alpha) << 24) |
                   ((out_red > 255u ? 255u : out_red) << 16) |
                   ((out_green > 255u ? 255u : out_green) << 8) |
                   (out_blue > 255u ? 255u : out_blue);
}

static void blit_overlay(sr_canvas *frame, const sr_canvas *source,
                         const sr_canvas *second, float mix,
                         int head_x, int head_y, int head_size,
                         overlay_mask mask, float opacity)
{
    int source_x0;
    int source_y0;
    int source_x1;
    int source_y1;
    int destination_x0;
    int destination_y0;
    int destination_x1;
    int destination_y1;
    int y;

    if (opacity <= 0.001f || head_size <= 0) return;
    mask_bounds(mask, &source_x0, &source_y0, &source_x1, &source_y1);
    destination_x0 = head_x + source_x0 * head_size / ART_SIZE;
    destination_y0 = head_y + source_y0 * head_size / ART_SIZE;
    destination_x1 = head_x + (source_x1 * head_size + ART_SIZE - 1) / ART_SIZE;
    destination_y1 = head_y + (source_y1 * head_size + ART_SIZE - 1) / ART_SIZE;
    if (destination_x0 < 0) destination_x0 = 0;
    if (destination_y0 < 0) destination_y0 = 0;
    if (destination_x1 > frame->w) destination_x1 = frame->w;
    if (destination_y1 > frame->h) destination_y1 = frame->h;
    for (y = destination_y0; y < destination_y1; ++y) {
        const int source_y = (y - head_y) * ART_SIZE / head_size;
        int x;
        for (x = destination_x0; x < destination_x1; ++x) {
            const int source_x = (x - head_x) * ART_SIZE / head_size;
            const float coverage = overlay_coverage(mask, (float)source_x,
                                                    (float)source_y);
            uint32_t pixel = source->px[
                (size_t)source_y * (size_t)source->w + (size_t)source_x];
            if (second != source && mix > 0.0f) {
                const uint32_t other = second->px[(size_t)source_y *
                    (size_t)second->w + (size_t)source_x];
                const unsigned int weight = (unsigned int)(clamp01(mix) * 256.0f + 0.5f);
                uint32_t mixed = 0u;
                for (unsigned int shift = 0u; shift < 32u; shift += 8u)
                    mixed |= ((((pixel >> shift) & 255u) * (256u - weight) +
                               ((other >> shift) & 255u) * weight + 128u) >> 8) << shift;
                pixel = mixed;
            }
            if ((pixel >> 24) != 0u && coverage > 0.001f)
                blend_premultiplied(
                    &frame->px[(size_t)y * (size_t)frame->w + (size_t)x],
                    pixel, opacity * coverage);
        }
    }
}

static void clear_sprites(kva_render_context *render)
{
    for (size_t i = 0u; i < KVA_EMOTION_COUNT + KVA_VISEME_COUNT; ++i)
        sr_canvas_free(&render->sprites[i].canvas);
    for (size_t i = 0u; i < 3u; ++i) {
        sr_canvas_free(&render->face_bands[i]);
        render->face_valid[i] = false;
    }
    render->sprite_pack = NULL;
    render->sprite_size = 0;
    render->sprite_bytes = 0u;
}

static const sr_canvas *plate(const kva_art_pack *pack, unsigned int slot, int *mask)
{
    if (slot < MOUTH_FIRST) { *mask = -1; return &pack->emotions[slot].canvas; }
    *mask = OVERLAY_MOUTH;
    return &pack->visemes[slot - MOUTH_FIRST].canvas;
}

static bool prepare_sprite(kva_render_context *render, const kva_art_pack *pack,
                            unsigned int slot, int size)
{
    int mask;
    const sr_canvas *source = plate(pack, slot, &mask);
    int x0 = 0, y0 = 0, x1 = ART_SIZE, y1 = ART_SIZE;
    sr_canvas *sprite = &render->sprites[slot].canvas;
    if (sprite->px != NULL) return true;
    if (mask >= 0) mask_bounds((overlay_mask)mask, &x0, &y0, &x1, &y1);
    x0 = x0 * size / ART_SIZE;
    y0 = y0 * size / ART_SIZE;
    x1 = (x1 * size + ART_SIZE - 1) / ART_SIZE;
    y1 = (y1 * size + ART_SIZE - 1) / ART_SIZE;
    const size_t bytes = (size_t)(x1 - x0) * (size_t)(y1 - y0) * 4u;
    if (bytes > SPRITE_BYTES_LIMIT - render->sprite_bytes ||
        !sr_canvas_init(sprite, x1 - x0, y1 - y0)) return false;
    for (int y = y0; y < y1; ++y) {
        const int sy = y * ART_SIZE / size;
        for (int x = x0; x < x1; ++x) {
            const int sx = x * ART_SIZE / size;
            uint32_t pixel = source->px[(size_t)sy * (size_t)source->w + (size_t)sx];
            if (mask >= 0) {
                const unsigned int coverage = (unsigned int)(overlay_coverage(
                    (overlay_mask)mask, (float)sx, (float)sy) * 255.0f + 0.5f);
                uint32_t masked = 0u;
                for (unsigned int shift = 0u; shift < 32u; shift += 8u)
                    masked |= ((((pixel >> shift) & 255u) * coverage + 127u) / 255u) << shift;
                pixel = masked;
            }
            sprite->px[(size_t)(y - y0) * (size_t)sprite->w + (size_t)(x - x0)] = pixel;
        }
    }
    render->sprites[slot].x = x0;
    render->sprites[slot].y = y0;
    render->sprite_bytes += bytes;
    ++render->sprite_builds;
    return true;
}

static void draw_layer(kva_render_context *render, const kva_art_pack *pack,
                       unsigned int first, unsigned int second, float mix,
                       float opacity, int x, int y, int size)
{
    if (opacity <= 0.001f) return;
    mix = clamp01(mix);
    if (mix >= 1.0f) first = second;
    if (mix <= 0.0f) second = first;
    mix = mix * mix * (3.0f - 2.0f * mix);
    if (prepare_sprite(render, pack, first, render->sprite_size) &&
        prepare_sprite(render, pack, second, render->sprite_size)) {
        const sr_canvas *a = &render->sprites[first].canvas;
        const sr_canvas *b = &render->sprites[second].canvas;
        const int x0 = render->sprites[first].x * size / render->sprite_size;
        const int y0 = render->sprites[first].y * size / render->sprite_size;
        const int x1 = ((render->sprites[first].x + a->w) * size + render->sprite_size - 1) / render->sprite_size;
        const int y1 = ((render->sprites[first].y + a->h) * size + render->sprite_size - 1) / render->sprite_size;
        sr_blit_scaled_mix(&render->frame, a, b, x + x0, y + y0,
                            x1 - x0, y1 - y0, mix, opacity);
    } else {
        /* Large displays or allocation pressure retain the native art path;
         * filling the cache must never cause a missing face or grow memory. */
        int mask;
        const sr_canvas *a = plate(pack, first, &mask);
        const sr_canvas *b = plate(pack, second, &mask);
        if (mask < 0) sr_blit_scaled_mix(&render->frame, a, b, x, y, size, size, mix, opacity);
        else blit_overlay(&render->frame, a, b, mix, x, y, size, (overlay_mask)mask, opacity);
    }
}

static float ease(float value)
{
    value = clamp01(value);
    return value * value * (3.0f - 2.0f * value);
}

static float lerp(float a, float b, float amount)
{
    return a + (b - a) * amount;
}

static float ear_angle(kva_ear_pose pose, bool right)
{
    if (pose == KVA_EARS_BACK) return right ? 0.065f : -0.065f;
    if (pose == KVA_EARS_PERKED) return right ? -0.035f : 0.035f;
    if (pose == KVA_EAR_COCK_LEFT && !right) return -0.06f;
    if (pose == KVA_EAR_COCK_RIGHT && right) return 0.06f;
    return 0.0f;
}

static float forelock_height(kva_forelock_pose pose)
{
    return pose == KVA_FORELOCK_HIGH ? -10.0f :
           pose == KVA_FORELOCK_LOW ? 8.0f : 0.0f;
}

static void draw_lids(sr_canvas *target, const sr_canvas *art,
                       const sr_mesh_vertex *vertices, float blink,
                       float scale, float origin_x)
{
    if (blink <= 0.0f) return;
    for (unsigned int side = 0u; side < 2u; ++side) {
        float xs[7], upper[7], lower[7];
        const unsigned int start = side == 0u ? 3u : 11u;
        for (unsigned int i = 0u; i < 5u; ++i) {
            const unsigned int col = start + i;
            xs[i + 1u] = vertices[6u * FACE_COLS + col].x;
            upper[i + 1u] = vertices[6u * FACE_COLS + col].y - 2.0f * scale;
            lower[i + 1u] = vertices[8u * FACE_COLS + col].y + 3.0f * scale;
        }
        xs[0] = xs[1] - (side == 0u ? 18.0f : 24.0f) * scale;
        xs[6] = xs[5] + (side == 0u ? 24.0f : 18.0f) * scale;
        upper[0] = lower[0] = side == 0u ? upper[1] : lower[1];
        upper[6] = lower[6] = side == 0u ? lower[5] : upper[5];
        for (unsigned int segment = 0u; segment < 6u; ++segment) {
            const float x0 = xs[segment], x1 = xs[segment + 1u];
            if (x1 <= x0) continue;
            const int left = (int)floorf(x0), right = (int)ceilf(x1);
            for (int x = left; x < right; ++x) {
                if (x < 0 || x >= target->w || (float)x + 0.5f < x0 || (float)x + 0.5f >= x1) continue;
                const float t = clamp01(((float)x + 0.5f - x0) / (x1 - x0));
                const float top = lerp(upper[segment], upper[segment + 1u], t);
                const float bottom = lerp(lower[segment], lower[segment + 1u], t);
                const float closed = lerp(top, bottom, 0.62f);
                const float lid_top = lerp(top, closed, blink);
                const float lid_bottom = lerp(bottom, closed, blink);
                /* Orange lid and cream lower rim sampled from the same face.
                 * These occlude the aperture; the iris is never scaled into
                 * the brow or nose, nor faded over a second iris. */
                const int ax = (int)fmaxf(0.0f, fminf((float)art->w - 1.0f,
                    ((float)x - origin_x) / (scale * ART_SIZE) * (float)art->w));
                const uint32_t skin = art->px[(size_t)(420 * art->h / ART_SIZE) * (size_t)art->w + (size_t)ax];
                const uint32_t cheek = art->px[(size_t)(704 * art->h / ART_SIZE) * (size_t)art->w + (size_t)ax];
                const int first_y = (int)floorf(top - scale);
                const int last_y = (int)ceilf(bottom + scale);
                for (int y = first_y; y < last_y; ++y) {
                    if (y < 0 || y >= target->h) continue;
                    const float center_y = (float)y + 0.5f;
                    float coverage = 0.0f;
                    uint32_t color = skin;
                    if (center_y <= closed) coverage = clamp01(lid_top - center_y + 0.5f);
                    else { coverage = clamp01(center_y - lid_bottom + 0.5f); color = cheek; }
                    coverage *= clamp01(center_y - top + 0.5f) * clamp01(bottom - center_y + 0.5f);
                    if (coverage > 0.0f) blend_premultiplied(
                        &target->px[(size_t)y * (size_t)target->w + (size_t)x], color, coverage);
                }
            }
            const float top0 = lerp(upper[segment], lower[segment], 0.62f * blink);
            const float top1 = lerp(upper[segment + 1u], lower[segment + 1u], 0.62f * blink);
            sr_line(target, x0, top0, x1, top1, 7.0f * scale,
                0x1b0d08, clamp01(blink * 4.0f), 0, 0);
        }
    }
}

static void draw_face(kva_render_context *render, const kva_art_pack *pack,
                       const kva_state *state, int x, int y, int size)
{
    sr_mesh_vertex vertices[FACE_POINTS];
    uint16_t indices[(FACE_ROWS - 1) * (FACE_COLS - 1) * 6];
    const unsigned int first = (unsigned int)(state->emotion_mix >= 1.0f ?
        state->pose_emotion : state->previous_emotion);
    const unsigned int second = (unsigned int)state->pose_emotion;
    const float mix = ease(state->emotion_mix);
    const float phase = clamp01(state->emotion_mix);
    const float change_blink = first == second || phase >= 1.0f ? 0.0f :
        phase < 0.4f ? ease((phase - 0.1f) / 0.3f) :
        phase <= 0.6f ? 1.0f : 1.0f - ease((phase - 0.6f) / 0.3f);
    const float blink = state->motion_mode == KVA_MOTION_NONE ? 0.0f :
        fmaxf(clamp01(state->blink_amount), change_blink);
    const float gaze = roundf(state->gaze * 64.0f) / 64.0f;
    const float scale = (float)render->sprite_size / (float)ART_SIZE;
    float first_points[FACE_POINTS][2], second_points[FACE_POINTS][2];
    face_shape(first, first_points);
    face_shape(second, second_points);
    const sr_canvas *a = &pack->emotions[first].canvas;
    const sr_canvas *b = &pack->emotions[second].canvas;
    if (prepare_sprite(render, pack, first, render->sprite_size)) a = &render->sprites[first].canvas;
    if (prepare_sprite(render, pack, second, render->sprite_size)) b = &render->sprites[second].canvas;
    for (unsigned int row = 0u; row < FACE_ROWS; ++row) {
        for (unsigned int col = 0u; col < FACE_COLS; ++col) {
            const unsigned int i = row * FACE_COLS + col;
            const float *p = first_points[i], *q = second_points[i];
            float px = lerp(p[0], q[0], mix), py = lerp(p[1], q[1], mix);
            if (row == 7u && ((col >= 4u && col <= 7u) || (col >= 11u && col <= 14u)))
                px += gaze * 9.0f * (1.0f - blink);
            if (state->motion_mode == KVA_MOTION_FULL && py < 400.0f) {
                const float height = clamp01((400.0f - py) / 336.0f);
                if (px < 300.0f || px > 724.0f) {
                    const bool right = px > 512.0f;
                    const float angle = lerp(ear_angle(state->previous_ear_pose, right),
                        ear_angle(state->ear_pose, right), ease(state->ear_mix)) * height;
                    const float pivot = right ? 794.0f : 230.0f;
                    px -= (py - 400.0f) * angle;
                    py += (px - pivot) * angle;
                } else {
                    const float center = clamp01(1.0f - fabsf(px - 512.0f) / 220.0f);
                    py += lerp(forelock_height(state->previous_forelock_pose),
                        forelock_height(state->forelock_pose), ease(state->forelock_mix)) * height * center;
                }
            }
            vertices[i] = (sr_mesh_vertex){px * scale, py * scale,
                p[0] / ART_SIZE, p[1] / ART_SIZE, q[0] / ART_SIZE, q[1] / ART_SIZE};
        }
    }
    static const unsigned int band_rows[] = {0u, 3u, 9u, FACE_ROWS - 1u};
    static const int band_y[] = {0, 400, 710, ART_SIZE};
    for (unsigned int band = 0u; band < 3u; ++band) {
        /* Split at pixel centers, using the mesh's top-left ownership rule.
         * Flooring an edge above a half pixel would omit a whole scanline. */
        const int top = (band_y[band] * render->sprite_size + ART_SIZE / 2 - 1) / ART_SIZE;
        const int bottom = (band_y[band + 1u] * render->sprite_size + ART_SIZE / 2 - 1) / ART_SIZE;
        sr_canvas *cached = &render->face_bands[band];
        const size_t bytes = (size_t)render->sprite_size * (size_t)(bottom - top) * 4u;
        if (cached->px == NULL && bytes <= SPRITE_BYTES_LIMIT - render->sprite_bytes &&
            sr_canvas_init(cached, render->sprite_size, bottom - top)) render->sprite_bytes += bytes;
        uint32_t key[12] = {first, second, 0u};
        (void)memcpy(&key[2], &mix, sizeof mix);
        if (band == 0u && state->motion_mode == KVA_MOTION_FULL) {
            key[3] = 1u;
            key[4] = (uint32_t)state->previous_ear_pose;
            key[5] = (uint32_t)state->ear_pose;
            (void)memcpy(&key[6], &state->ear_mix, sizeof state->ear_mix);
            key[7] = (uint32_t)state->previous_forelock_pose;
            key[8] = (uint32_t)state->forelock_pose;
            (void)memcpy(&key[9], &state->forelock_mix, sizeof state->forelock_mix);
        }
        if (band == 1u) {
            (void)memcpy(&key[3], &blink, sizeof blink);
            (void)memcpy(&key[4], &gaze, sizeof gaze);
        }
        if (cached->px == NULL || !render->face_valid[band] ||
            memcmp(key, render->face_keys[band], sizeof key) != 0) {
            size_t count = 0u;
            for (unsigned int row = band_rows[band]; row < band_rows[band + 1u]; ++row) {
                for (unsigned int col = 0u; col + 1u < FACE_COLS; ++col) {
                    const uint16_t tl = (uint16_t)(row * FACE_COLS + col);
                    const uint16_t tr = (uint16_t)(tl + 1u);
                    const uint16_t bl = (uint16_t)(tl + FACE_COLS);
                    const uint16_t br = (uint16_t)(bl + 1u);
                    indices[count++] = tl; indices[count++] = tr; indices[count++] = br;
                    indices[count++] = tl; indices[count++] = br; indices[count++] = bl;
                }
            }
            sr_mesh_vertex local[FACE_POINTS];
            (void)memcpy(local, vertices, sizeof local);
            sr_canvas *target = cached->px != NULL ? cached : &render->frame;
            if (cached->px != NULL) (void)memset(cached->px, 0, bytes);
            for (unsigned int i = 0u; i < FACE_POINTS; ++i) {
                if (cached->px != NULL) local[i].y -= (float)top;
                else {
                    local[i].x = (float)x + local[i].x * (float)size / (float)render->sprite_size;
                    local[i].y = (float)y + local[i].y * (float)size / (float)render->sprite_size;
                }
            }
            /* Preserve one iris texture throughout the shape morph. Its
             * handover is hidden at the closed point of a transition blink;
             * slightly different highlights cannot become double pupils. */
            const float texture_mix = band == 1u ? (mix < 0.5f ? 0.0f : 1.0f) : mix;
            sr_blit_mesh_mix(target, a, b, local, FACE_POINTS, indices, count / 3u, texture_mix, 1.0f);
            if (band == 1u) draw_lids(target, texture_mix < 0.5f ? a : b, local, blink,
                cached->px != NULL ? scale : (float)size / ART_SIZE,
                cached->px != NULL ? 0.0f : (float)x);
            (void)memcpy(render->face_keys[band], key, sizeof key);
            render->face_valid[band] = cached->px != NULL;
            ++render->face_builds;
        }
        if (cached->px != NULL) {
            const int dy0 = top * size / render->sprite_size;
            const int dy1 = bottom * size / render->sprite_size;
            sr_blit_scaled(&render->frame, cached, x, y + dy0, size, dy1 - dy0, 1.0f);
        }
    }
}

static void draw_embers(sr_canvas *frame, const kva_state *state,
                        int head_x, int head_y, int head_size)
{
    static const float positions[][2] = {
        {-0.08f, 0.54f}, {1.08f, 0.47f}, {-0.03f, 0.27f},
        {1.03f, 0.72f}, {0.08f, 0.84f}, {0.91f, 0.16f},
        {0.18f, 0.08f}, {0.83f, 0.91f}, {0.01f, 0.69f},
        {0.97f, 0.32f}, {0.29f, -0.01f}, {0.69f, 0.03f}
    };
    const float time = (float)state->tick / (float)KVA_SIMULATION_HZ;
    const size_t count = (size_t)(4.0f + state->flame_energy * 8.0f);
    size_t index;

    if (state->motion_mode != KVA_MOTION_FULL) return;
    for (index = 0u; index < count &&
         index < sizeof positions / sizeof positions[0]; ++index) {
        const float flicker = 0.55f + 0.45f *
            sinf(time * (3.1f + (float)index * 0.17f) + (float)index);
        const float rise = fmodf(time * (8.0f + (float)(index % 3u) * 2.0f),
                                 34.0f);
        const float x = (float)head_x + positions[index][0] * (float)head_size;
        const float y = (float)head_y + positions[index][1] * (float)head_size -
                        rise;
        const float radius = 1.5f + 3.2f * flicker;
        sr_fill_circle(frame, x, y, radius * 2.2f, 0xff4a18,
                       0.08f * flicker);
        sr_fill_circle(frame, x, y, radius, 0xffb52e,
                       0.55f + 0.3f * flicker);
        sr_fill_circle(frame, x, y - radius * 0.25f, radius * 0.42f,
                       0xfff3a0, 0.9f);
    }
}

static uint32_t emotion_glow(kva_emotion emotion)
{
    switch (emotion) {
    case KVA_EMOTION_JOY: return 0xffc04a;
    case KVA_EMOTION_EXCITEMENT: return 0xff6b35;
    case KVA_EMOTION_CONCERN: return 0x79a8d8;
    case KVA_EMOTION_SADNESS: return 0x6886b7;
    case KVA_EMOTION_DETERMINATION: return 0xe34b32;
    case KVA_EMOTION_SURPRISE: return 0xffd66b;
    case KVA_EMOTION_THOUGHTFUL: return 0xa987d8;
    default: return 0xf28c28;
    }
}

bool kva_render_context_resize(kva_render_context *render, int width,
                               int height)
{
    sr_canvas replacement = {0};
    uint8_t *rgba;
    size_t byte_count;

    if (render == NULL || width < 1 || height < 1 ||
        (size_t)width > SIZE_MAX / (size_t)height ||
        (size_t)width * (size_t)height > SIZE_MAX / 4u)
        return false;
    byte_count = (size_t)width * (size_t)height * 4u;
    if (!sr_canvas_init(&replacement, width, height)) return false;
    rgba = malloc(byte_count);
    if (rgba == NULL) {
        sr_canvas_free(&replacement);
        return false;
    }
    sr_canvas_free(&render->frame);
    free(render->rgba);
    clear_sprites(render);
    render->frame = replacement;
    render->rgba = rgba;
    render->rgba_capacity = byte_count;
    return true;
}

void kva_render_context_clear(kva_render_context *render)
{
    if (render == NULL) return;
    sr_canvas_free(&render->frame);
    free(render->rgba);
    clear_sprites(render);
    *render = (kva_render_context){0};
}

static bool render_scene(kva_render_context *render, const kva_art_pack *pack,
                      const kva_state *state, const char *text,
                      const kva_speech_snapshot *speech, bool interactive,
                      bool portrait)
{
    const float ui_space = portrait ? 0.0f : interactive ? 150.0f : 52.0f;
    float available_height;
    float desired;
    int head_size;
    int head_x;
    int head_y;
    float scale_motion;

    if (render == NULL || pack == NULL || state == NULL || !pack->loaded ||
        render->frame.px == NULL || render->rgba == NULL)
        return false;
    available_height = (float)render->frame.h - ui_space - 34.0f;
    desired = minimum_float((float)render->frame.w * 0.77f, available_height * 1.08f);
    if (desired < 180.0f) desired = 180.0f;
    if (render->sprite_pack != pack || render->sprite_size != (int)desired) {
        clear_sprites(render);
        render->sprite_pack = pack;
        render->sprite_size = (int)desired;
    }
    scale_motion = state->motion_mode == KVA_MOTION_FULL
        ? 1.0f + (state->breath - 0.5f) * 0.012f
        : 1.0f;
    head_size = (int)(desired * scale_motion);
    head_x = (render->frame.w - head_size) / 2 +
             (int)(state->head_sway * (float)head_size);
    head_y = 22 + (int)(state->head_bob * (float)head_size);

    draw_background(&render->frame, state);
    sr_fill_circle(&render->frame, (float)(head_x + head_size / 2),
                   (float)(head_y + head_size / 2),
                   (float)head_size * 0.44f,
                   mix_rgb(emotion_glow(state->previous_emotion),
                       emotion_glow(state->pose_emotion), ease(state->emotion_mix)),
                   0.055f + state->flame_energy * 0.035f);
    sr_fill_ellipse(&render->frame,
                    (float)(head_x + head_size / 2),
                    (float)(head_y + (int)((float)head_size * 0.88f)),
                    (float)head_size * 0.35f,
                    (float)head_size * 0.055f,
                    0x05060b, 0.42f);

    draw_face(render, pack, state, head_x, head_y, head_size);
    if (state->mouth_amount > 0.0f)
        draw_layer(render, pack, MOUTH_FIRST + (unsigned int)state->previous_viseme,
            MOUTH_FIRST + (unsigned int)state->viseme, state->viseme_mix,
            state->mouth_amount, head_x, head_y, head_size);
    draw_embers(&render->frame, state, head_x, head_y, head_size);
    if (!portrait) kva_ui_draw(&render->frame, state, text, speech, interactive);
    return sr_pack_rgba(&render->frame, render->rgba,
                        render->rgba_capacity);
}

bool kva_render_frame(kva_render_context *render, const kva_art_pack *pack,
                      const kva_state *state, const char *text,
                      const kva_speech_snapshot *speech, bool interactive)
{
    return render_scene(render, pack, state, text, speech, interactive, false);
}

bool kva_render_portrait(kva_render_context *render, const kva_art_pack *pack,
                         const kva_state *state)
{
    return render_scene(render, pack, state, "", NULL, false, true);
}
