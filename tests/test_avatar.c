#include "kilix_avatar.h"

#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(condition)                                                      \
    do {                                                                      \
        if (!(condition)) {                                                   \
            (void)fprintf(stderr, "%s:%d: check failed: %s\n",            \
                          __FILE__, __LINE__, #condition);                     \
            return false;                                                     \
        }                                                                     \
    } while (false)

static bool same_state(const kva_state *left, const kva_state *right)
{
    return left->tick == right->tick &&
           left->random_state == right->random_state &&
           left->next_blink_tick == right->next_blink_tick &&
           left->blink_started_tick == right->blink_started_tick &&
           left->next_gaze_tick == right->next_gaze_tick &&
           left->next_ear_tick == right->next_ear_tick &&
           left->next_viseme_tick == right->next_viseme_tick &&
           left->emotion == right->emotion &&
           left->previous_emotion == right->previous_emotion &&
           left->viseme == right->viseme &&
           left->eye_pose == right->eye_pose &&
           left->ear_pose == right->ear_pose &&
           left->forelock_pose == right->forelock_pose &&
           left->motion_mode == right->motion_mode &&
           left->emotion_mix == right->emotion_mix &&
           left->blink_amount == right->blink_amount &&
           left->mouth_amount == right->mouth_amount &&
           left->head_bob == right->head_bob &&
           left->head_sway == right->head_sway &&
           left->breath == right->breath &&
           left->flame_energy == right->flame_energy &&
           left->speaking == right->speaking;
}

static bool test_emotions(void)
{
    static const char *const names[] = {
        "neutral", "joy", "excitement", "concern", "sadness",
        "determination", "surprise", "thoughtful"
    };
    unsigned int index;

    for (index = 0u; index < KVA_EMOTION_COUNT; ++index) {
        kva_emotion emotion = KVA_EMOTION_NEUTRAL;
        CHECK(kva_emotion_parse(names[index], &emotion));
        CHECK((unsigned int)emotion == index);
        CHECK(strcmp(kva_emotion_name(emotion), names[index]) == 0);
    }
    {
        kva_emotion unchanged = KVA_EMOTION_JOY;
        CHECK(!kva_emotion_parse("angry", &unchanged));
        CHECK(unchanged == KVA_EMOTION_JOY);
    }
    return true;
}

static bool test_determinism(void)
{
    kva_state first;
    kva_state second;
    unsigned int tick;

    kva_state_init(&first, UINT64_C(123456), KVA_MOTION_FULL);
    kva_state_init(&second, UINT64_C(123456), KVA_MOTION_FULL);
    kva_state_set_emotion(&first, KVA_EMOTION_EXCITEMENT);
    kva_state_set_emotion(&second, KVA_EMOTION_EXCITEMENT);
    kva_state_set_speaking(&first, true);
    kva_state_set_speaking(&second, true);
    for (tick = 0u; tick < 1200u; ++tick) {
        kva_state_step(&first);
        kva_state_step(&second);
        CHECK(same_state(&first, &second));
    }
    CHECK(first.viseme < KVA_VISEME_COUNT);
    CHECK(first.emotion_mix == 1.0f);
    return true;
}

static bool test_motion_modes(void)
{
    kva_state state;
    unsigned int tick;

    kva_state_init(&state, 7u, KVA_MOTION_NONE);
    kva_state_set_speaking(&state, true);
    for (tick = 0u; tick < 600u; ++tick) kva_state_step(&state);
    CHECK(state.head_bob == 0.0f);
    CHECK(state.head_sway == 0.0f);
    CHECK(state.blink_amount == 0.0f);
    CHECK(state.eye_pose == KVA_EYE_OPEN);
    CHECK(state.mouth_amount > 0.9f);
    kva_state_set_speaking(&state, false);
    for (tick = 0u; tick < 30u; ++tick) kva_state_step(&state);
    CHECK(state.mouth_amount == 0.0f);
    CHECK(state.viseme == KVA_VISEME_REST);
    return true;
}

static bool test_utf8(void)
{
    char text[32] = {0};
    size_t length = 0u;
    static const char expected[] = "A\xe2\x98\x83\xf0\x9f\x94\xa5";

    CHECK(kva_utf8_append(text, sizeof text, &length, (uint32_t)'A'));
    CHECK(kva_utf8_append(text, sizeof text, &length, 0x2603u));
    CHECK(kva_utf8_append(text, sizeof text, &length, 0x1f525u));
    CHECK(strcmp(text, expected) == 0);
    CHECK(kva_utf8_validate(text, length));
    CHECK(kva_utf8_backspace(text, &length));
    CHECK(strcmp(text, "A\xe2\x98\x83") == 0);
    CHECK(!kva_utf8_validate("\xc0\x80", 2u));
    CHECK(!kva_utf8_append(text, sizeof text, &length, 0xd800u));
    return true;
}

int main(void)
{
    if (!test_emotions() || !test_determinism() || !test_motion_modes() ||
        !test_utf8())
        return EXIT_FAILURE;
    (void)puts("avatar state tests: PASS");
    return EXIT_SUCCESS;
}
