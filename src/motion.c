#include "kilix_avatar.h"

#include <math.h>
#include <string.h>

static const char *const emotion_names[KVA_EMOTION_COUNT] = {
    "neutral", "joy", "excitement", "concern", "sadness",
    "determination", "surprise", "thoughtful"
};

static uint64_t random_next(kva_state *state)
{
    uint64_t value = state->random_state;

    value ^= value >> 12;
    value ^= value << 25;
    value ^= value >> 27;
    state->random_state = value;
    return value * UINT64_C(2685821657736338717);
}

static uint64_t random_range(kva_state *state, uint64_t minimum,
                             uint64_t maximum)
{
    const uint64_t span = maximum - minimum + 1u;
    return minimum + random_next(state) % span;
}

static float clamp01(float value)
{
    if (value < 0.0f) return 0.0f;
    if (value > 1.0f) return 1.0f;
    return value;
}

static float smooth_toward(float current, float target, float amount)
{
    return current + (target - current) * clamp01(amount);
}

const char *kva_emotion_name(kva_emotion emotion)
{
    if ((unsigned int)emotion >= KVA_EMOTION_COUNT) return "neutral";
    return emotion_names[(unsigned int)emotion];
}

bool kva_emotion_parse(const char *name, kva_emotion *emotion)
{
    unsigned int index;

    if (name == NULL || emotion == NULL) return false;
    for (index = 0u; index < KVA_EMOTION_COUNT; ++index) {
        if (strcmp(name, emotion_names[index]) == 0) {
            *emotion = (kva_emotion)index;
            return true;
        }
    }
    return false;
}

const char *kva_motion_mode_name(kva_motion_mode mode)
{
    if (mode == KVA_MOTION_REDUCED) return "reduced";
    if (mode == KVA_MOTION_NONE) return "mouth only";
    return "full";
}

void kva_state_init(kva_state *state, uint64_t seed,
                    kva_motion_mode motion_mode)
{
    if (state == NULL) return;
    *state = (kva_state){0};
    state->random_state = seed != 0u ? seed : UINT64_C(0x4b696c6978466972);
    state->emotion = KVA_EMOTION_NEUTRAL;
    state->previous_emotion = KVA_EMOTION_NEUTRAL;
    state->pose_emotion = KVA_EMOTION_NEUTRAL;
    state->emotion_mix = 1.0f;
    state->viseme = KVA_VISEME_REST;
    state->previous_viseme = KVA_VISEME_REST;
    state->viseme_mix = state->ear_mix = state->forelock_mix = 1.0f;
    state->eye_pose = KVA_EYE_OPEN;
    state->ear_pose = KVA_EARS_RELAXED;
    state->forelock_pose = KVA_FORELOCK_MEDIUM;
    state->previous_forelock_pose = KVA_FORELOCK_MEDIUM;
    state->motion_mode = motion_mode;
    state->next_blink_tick = random_range(state, 150u, 280u);
    state->next_gaze_tick = random_range(state, 210u, 330u);
    state->next_ear_tick = random_range(state, 240u, 420u);
    state->next_viseme_tick = 1u;
}

void kva_state_set_emotion(kva_state *state, kva_emotion emotion)
{
    if (state == NULL || (unsigned int)emotion >= KVA_EMOTION_COUNT ||
        state->emotion == emotion)
        return;
    state->emotion = emotion;
    /* Finish the current morph before taking the newest target. A rapid
     * stream of labels must not jump back to a half-finished source pose. */
    if (state->emotion_mix >= 1.0f) {
        state->previous_emotion = state->pose_emotion;
        state->pose_emotion = emotion;
        state->emotion_mix = 0.0f;
    }
}

void kva_state_set_speaking(kva_state *state, bool speaking)
{
    if (state == NULL || state->speaking == speaking) return;
    state->speaking = speaking;
    state->next_viseme_tick = state->tick;
    if (!speaking) {
        state->previous_viseme = state->viseme;
        state->viseme = KVA_VISEME_REST;
        state->viseme_mix = 0.0f;
        state->speech_emphasis = 0.0f;
    }
}

void kva_state_set_motion_mode(kva_state *state, kva_motion_mode mode)
{
    if (state == NULL) return;
    state->motion_mode = mode;
    if (mode != KVA_MOTION_FULL) {
        state->gaze = 0.0f;
        state->ear_pose = KVA_EARS_RELAXED;
        state->forelock_pose = KVA_FORELOCK_MEDIUM;
        state->previous_ear_pose = state->ear_pose;
        state->previous_forelock_pose = state->forelock_pose;
        state->ear_mix = state->forelock_mix = 1.0f;
    }
    if (mode == KVA_MOTION_NONE) {
        state->eye_pose = KVA_EYE_OPEN;
        state->blink_amount = 0.0f;
    }
}

static kva_viseme next_viseme(const kva_state *state)
{
    static const kva_viseme sequence[] = {
        KVA_VISEME_CLOSED_MBP, KVA_VISEME_OPEN_AH, KVA_VISEME_WIDE_EI,
        KVA_VISEME_OPEN_AH, KVA_VISEME_ROUND_OUWQ, KVA_VISEME_TEETH_FV,
        KVA_VISEME_OPEN_AH, KVA_VISEME_TONGUE_LTH, KVA_VISEME_REST
    };
    return sequence[(state->tick / 7u) %
                    (sizeof sequence / sizeof sequence[0])];
}

static void update_blink(kva_state *state)
{
    const uint64_t duration = state->motion_mode == KVA_MOTION_REDUCED
                                  ? 24u
                                  : 12u;

    if (state->tick >= state->next_blink_tick &&
        state->blink_started_tick == 0u) {
        state->blink_started_tick = state->tick;
    }
    if (state->blink_started_tick != 0u) {
        const uint64_t elapsed = state->tick - state->blink_started_tick;
        if (elapsed >= duration) {
            state->blink_amount = 0.0f;
            state->blink_started_tick = 0u;
            state->next_blink_tick = state->tick +
                random_range(state, 150u, 310u);
        } else {
            const float phase = (float)elapsed / (float)duration;
            const float closure = phase < 0.33f
                ? phase / 0.33f
                : (1.0f - phase) / 0.67f;
            state->blink_amount = closure * closure * (3.0f - 2.0f * closure);
        }
    }
}

static void update_gaze(kva_state *state)
{
    if (state->speaking) {
        state->eye_pose = KVA_EYE_OPEN;
        return;
    }
    if (state->tick < state->next_gaze_tick) return;
    if (state->eye_pose == KVA_EYE_OPEN) {
        state->eye_pose = (random_next(state) & 1u) != 0u
                              ? KVA_EYE_GAZE_LEFT
                              : KVA_EYE_GAZE_RIGHT;
        state->next_gaze_tick = state->tick + random_range(state, 35u, 75u);
    } else {
        state->eye_pose = KVA_EYE_OPEN;
        state->next_gaze_tick = state->tick + random_range(state, 190u, 360u);
    }
}

static void update_ears(kva_state *state)
{
    if (state->tick < state->next_ear_tick) return;
    state->previous_ear_pose = state->ear_pose;
    state->ear_mix = 0.0f;
    if (state->ear_pose == KVA_EARS_RELAXED) {
        state->ear_pose = state->emotion == KVA_EMOTION_SADNESS ||
                          state->emotion == KVA_EMOTION_CONCERN ? KVA_EARS_BACK :
                          state->emotion == KVA_EMOTION_THOUGHTFUL ? KVA_EAR_COCK_LEFT :
                          state->emotion == KVA_EMOTION_JOY ||
                          state->emotion == KVA_EMOTION_EXCITEMENT ? KVA_EARS_PERKED :
                          (kva_ear_pose)random_range(state, (uint64_t)KVA_EARS_PERKED,
                                                       (uint64_t)KVA_EAR_COCK_RIGHT);
        state->next_ear_tick = state->tick + random_range(state, 40u, 90u);
    } else {
        state->ear_pose = KVA_EARS_RELAXED;
        state->next_ear_tick = state->tick + random_range(state, 240u, 450u);
    }
}

void kva_state_step(kva_state *state)
{
    float time;
    float emotion_energy;

    if (state == NULL) return;
    time = (float)state->tick / (float)KVA_SIMULATION_HZ;
    ++state->tick;
    if (state->emotion_mix < 1.0f)
        state->emotion_mix = clamp01(state->emotion_mix + 1.0f / 24.0f);
    else if (state->pose_emotion != state->emotion) {
        state->previous_emotion = state->pose_emotion;
        state->pose_emotion = state->emotion;
        state->emotion_mix = 0.0f;
    }
    state->viseme_mix = clamp01(state->viseme_mix + 1.0f / 3.0f);
    state->ear_mix = clamp01(state->ear_mix + 1.0f / 10.0f);
    state->forelock_mix = clamp01(state->forelock_mix + 1.0f / 10.0f);
    state->speech_beat = smooth_toward(state->speech_beat, state->speech_emphasis, 0.32f);
    emotion_energy = state->emotion == KVA_EMOTION_EXCITEMENT ? 1.0f :
                     state->emotion == KVA_EMOTION_DETERMINATION ? 0.85f :
                     state->emotion == KVA_EMOTION_SADNESS ? 0.28f : 0.58f;

    if (state->motion_mode != KVA_MOTION_NONE) update_blink(state);
    if (state->motion_mode == KVA_MOTION_FULL) {
        update_gaze(state);
        state->gaze = smooth_toward(state->gaze,
            state->eye_pose == KVA_EYE_GAZE_LEFT ? -1.0f :
            state->eye_pose == KVA_EYE_GAZE_RIGHT ? 1.0f : 0.0f, 0.28f);
        update_ears(state);
        const float flicker = sinf(time * 2.3f) + 0.25f * sinf(time * 4.1f);
        const kva_forelock_pose pose = flicker > 0.62f ? KVA_FORELOCK_HIGH :
            flicker < -0.62f ? KVA_FORELOCK_LOW : KVA_FORELOCK_MEDIUM;
        if (pose != state->forelock_pose) {
            state->previous_forelock_pose = state->forelock_pose;
            state->forelock_pose = pose;
            state->forelock_mix = 0.0f;
        }
        state->head_bob = sinf(time * 1.7f) * (0.003f + emotion_energy * 0.004f) -
                          state->speech_beat * 0.008f;
        state->head_sway = sinf(time * 0.73f) * (0.002f + emotion_energy * 0.003f);
        state->breath = 0.5f + 0.5f * sinf(time * 1.5f);
    } else {
        state->head_bob = 0.0f;
        state->head_sway = 0.0f;
        state->breath = 0.5f;
    }

    if (state->speaking && !state->speech_driven && state->tick >= state->next_viseme_tick) {
        state->previous_viseme = state->viseme;
        state->viseme = next_viseme(state);
        state->viseme_mix = 0.0f;
        state->next_viseme_tick = state->tick + 7u;
    }
    state->mouth_amount = smooth_toward(
        state->mouth_amount, state->speaking ? 1.0f : 0.0f,
        state->speaking ? 0.42f : 0.28f);
    if (!state->speaking && state->mouth_amount < 0.02f) {
        state->mouth_amount = 0.0f;
        state->viseme = KVA_VISEME_REST;
    }

    if (state->motion_mode == KVA_MOTION_NONE) emotion_energy = 0.32f;
    if (state->speaking && state->motion_mode == KVA_MOTION_FULL)
        emotion_energy += 0.08f + state->speech_beat * 0.14f;
    state->flame_energy = smooth_toward(state->flame_energy, clamp01(emotion_energy +
        (state->motion_mode == KVA_MOTION_FULL ? 0.08f * sinf(time * 5.3f)
                                                : 0.0f)), 0.12f);
}

bool kva_utf8_append(char *text, size_t capacity, size_t *length,
                     uint32_t codepoint)
{
    unsigned char encoded[4];
    size_t count;

    if (text == NULL || length == NULL || capacity == 0u ||
        *length >= capacity || codepoint == 0u || codepoint > 0x10ffffu ||
        (codepoint >= 0xd800u && codepoint <= 0xdfffu))
        return false;
    if (codepoint <= 0x7fu) {
        encoded[0] = (unsigned char)codepoint;
        count = 1u;
    } else if (codepoint <= 0x7ffu) {
        encoded[0] = (unsigned char)(0xc0u | (codepoint >> 6));
        encoded[1] = (unsigned char)(0x80u | (codepoint & 0x3fu));
        count = 2u;
    } else if (codepoint <= 0xffffu) {
        encoded[0] = (unsigned char)(0xe0u | (codepoint >> 12));
        encoded[1] = (unsigned char)(0x80u | ((codepoint >> 6) & 0x3fu));
        encoded[2] = (unsigned char)(0x80u | (codepoint & 0x3fu));
        count = 3u;
    } else {
        encoded[0] = (unsigned char)(0xf0u | (codepoint >> 18));
        encoded[1] = (unsigned char)(0x80u | ((codepoint >> 12) & 0x3fu));
        encoded[2] = (unsigned char)(0x80u | ((codepoint >> 6) & 0x3fu));
        encoded[3] = (unsigned char)(0x80u | (codepoint & 0x3fu));
        count = 4u;
    }
    if (*length + count >= capacity) return false;
    (void)memcpy(text + *length, encoded, count);
    *length += count;
    text[*length] = '\0';
    return true;
}

bool kva_utf8_backspace(char *text, size_t *length)
{
    size_t index;

    if (text == NULL || length == NULL || *length == 0u) return false;
    index = *length - 1u;
    while (index > 0u &&
           (((unsigned char)text[index] & 0xc0u) == 0x80u))
        --index;
    *length = index;
    text[index] = '\0';
    return true;
}

bool kva_utf8_validate(const char *text, size_t length)
{
    size_t index = 0u;

    if (text == NULL) return false;
    while (index < length) {
        const unsigned char first = (unsigned char)text[index];
        uint32_t value;
        size_t continuation;
        size_t count;

        if (first <= 0x7fu) {
            if (first == 0u) return false;
            ++index;
            continue;
        }
        if (first >= 0xc2u && first <= 0xdfu) {
            value = (uint32_t)(first & 0x1fu);
            count = 1u;
        } else if (first >= 0xe0u && first <= 0xefu) {
            value = (uint32_t)(first & 0x0fu);
            count = 2u;
        } else if (first >= 0xf0u && first <= 0xf4u) {
            value = (uint32_t)(first & 0x07u);
            count = 3u;
        } else {
            return false;
        }
        if (index + count >= length) return false;
        for (continuation = 1u; continuation <= count; ++continuation) {
            const unsigned char byte = (unsigned char)text[index + continuation];
            if ((byte & 0xc0u) != 0x80u) return false;
            value = (value << 6) | (uint32_t)(byte & 0x3fu);
        }
        if ((count == 2u && value < 0x800u) ||
            (count == 3u && value < 0x10000u) ||
            value > 0x10ffffu || (value >= 0xd800u && value <= 0xdfffu))
            return false;
        index += count + 1u;
    }
    return true;
}
