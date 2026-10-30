#ifndef KILIX_AVATAR_H
#define KILIX_AVATAR_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define KVA_VERSION_MAJOR 0
#define KVA_VERSION_MINOR 1
#define KVA_VERSION_PATCH 0
#define KVA_VERSION_STRING "0.1.0-dev"

#define KVA_SIMULATION_HZ 60u
#define KVA_EMOTION_COUNT 8u
#define KVA_VISEME_COUNT 7u
#define KVA_EYE_COUNT 5u
#define KVA_EAR_COUNT 5u
#define KVA_FORELOCK_COUNT 5u
#define KVA_TEXT_CAPACITY 4096u
#define KVA_ANIMATION_VERSION 2
#define KVA_SPEECH_CUES 4096u

typedef enum kva_emotion {
    KVA_EMOTION_NEUTRAL = 0,
    KVA_EMOTION_JOY,
    KVA_EMOTION_EXCITEMENT,
    KVA_EMOTION_CONCERN,
    KVA_EMOTION_SADNESS,
    KVA_EMOTION_DETERMINATION,
    KVA_EMOTION_SURPRISE,
    KVA_EMOTION_THOUGHTFUL
} kva_emotion;

typedef enum kva_viseme {
    KVA_VISEME_REST = 0,
    KVA_VISEME_CLOSED_MBP,
    KVA_VISEME_OPEN_AH,
    KVA_VISEME_WIDE_EI,
    KVA_VISEME_ROUND_OUWQ,
    KVA_VISEME_TEETH_FV,
    KVA_VISEME_TONGUE_LTH
} kva_viseme;

typedef enum kva_eye_pose {
    KVA_EYE_OPEN = 0,
    KVA_EYE_SOFT_HALF,
    KVA_EYE_CLOSED,
    KVA_EYE_GAZE_LEFT,
    KVA_EYE_GAZE_RIGHT
} kva_eye_pose;

typedef enum kva_ear_pose {
    KVA_EARS_RELAXED = 0,
    KVA_EARS_PERKED,
    KVA_EARS_BACK,
    KVA_EAR_COCK_LEFT,
    KVA_EAR_COCK_RIGHT
} kva_ear_pose;

typedef enum kva_forelock_pose {
    KVA_FORELOCK_LOW = 0,
    KVA_FORELOCK_MEDIUM,
    KVA_FORELOCK_HIGH,
    KVA_FORELOCK_LEFT,
    KVA_FORELOCK_RIGHT
} kva_forelock_pose;

typedef enum kva_motion_mode {
    KVA_MOTION_FULL = 0,
    KVA_MOTION_REDUCED,
    KVA_MOTION_NONE
} kva_motion_mode;

/* A bounded, allocation-free estimate from text, not a phoneme alignment
 * supplied by the voice engine. Build once per utterance; sample by elapsed
 * playback time. Unsupported scripts get a gentle syllable pulse. */
typedef struct kva_speech_cue {
    uint32_t end_ms;
    kva_viseme viseme;
    float emphasis;
} kva_speech_cue;

typedef struct kva_speech_plan {
    kva_speech_cue cues[KVA_SPEECH_CUES];
    size_t count;
    uint32_t duration_ms;
} kva_speech_plan;

bool kva_speech_plan_build(kva_speech_plan *plan, const char *text, int rate);

/* Pure, deterministic animation state. The render and speech owners only
 * communicate with it through explicit inputs, so a fixed seed and sequence
 * of calls reproduce the same frame state. */
typedef struct kva_state {
    uint64_t tick;
    uint64_t random_state;
    uint64_t next_blink_tick;
    uint64_t blink_started_tick;
    uint64_t next_gaze_tick;
    uint64_t next_ear_tick;
    uint64_t next_viseme_tick;
    kva_emotion emotion;
    kva_emotion previous_emotion;
    kva_emotion pose_emotion;
    kva_viseme viseme;
    kva_viseme previous_viseme;
    kva_eye_pose eye_pose;
    kva_ear_pose ear_pose;
    kva_forelock_pose forelock_pose;
    kva_ear_pose previous_ear_pose;
    kva_forelock_pose previous_forelock_pose;
    kva_motion_mode motion_mode;
    float emotion_mix;
    float blink_amount;
    float gaze;
    float mouth_amount;
    float viseme_mix;
    float ear_mix;
    float forelock_mix;
    float speech_emphasis;
    float speech_beat;
    float head_bob;
    float head_sway;
    float breath;
    float flame_energy;
    bool speaking;
    bool speech_driven;
} kva_state;

void kva_state_init(kva_state *state, uint64_t seed,
                    kva_motion_mode motion_mode);
void kva_state_set_emotion(kva_state *state, kva_emotion emotion);
void kva_state_set_speaking(kva_state *state, bool speaking);
void kva_state_set_motion_mode(kva_state *state, kva_motion_mode mode);
void kva_state_step(kva_state *state);
void kva_state_follow_speech(kva_state *state, const kva_speech_plan *plan,
                             uint64_t elapsed_ms, bool playing);

const char *kva_emotion_name(kva_emotion emotion);
bool kva_emotion_parse(const char *name, kva_emotion *emotion);
const char *kva_motion_mode_name(kva_motion_mode mode);

/* Append one Unicode scalar as UTF-8 without splitting the bounded buffer. */
bool kva_utf8_append(char *text, size_t capacity, size_t *length,
                     uint32_t codepoint);
bool kva_utf8_backspace(char *text, size_t *length);
bool kva_utf8_validate(const char *text, size_t length);

#ifdef __cplusplus
}
#endif

#endif /* KILIX_AVATAR_H */
