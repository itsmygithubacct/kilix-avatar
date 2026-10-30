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
           left->pose_emotion == right->pose_emotion &&
           left->viseme == right->viseme &&
           left->previous_viseme == right->previous_viseme &&
           left->eye_pose == right->eye_pose &&
           left->ear_pose == right->ear_pose &&
           left->forelock_pose == right->forelock_pose &&
           left->previous_ear_pose == right->previous_ear_pose &&
           left->previous_forelock_pose == right->previous_forelock_pose &&
           left->motion_mode == right->motion_mode &&
           left->emotion_mix == right->emotion_mix &&
           left->blink_amount == right->blink_amount &&
           left->gaze == right->gaze &&
           left->mouth_amount == right->mouth_amount &&
           left->viseme_mix == right->viseme_mix &&
           left->ear_mix == right->ear_mix &&
           left->forelock_mix == right->forelock_mix &&
           left->speech_emphasis == right->speech_emphasis &&
           left->speech_beat == right->speech_beat &&
           left->speech_driven == right->speech_driven &&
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

static bool test_expression_continuity(void)
{
    kva_state state;
    kva_state_init(&state, 42u, KVA_MOTION_FULL);
    kva_state_set_emotion(&state, KVA_EMOTION_JOY);
    for (unsigned int i = 0u; i < 6u; ++i) kva_state_step(&state);
    const float progress = state.emotion_mix;
    kva_state_set_emotion(&state, KVA_EMOTION_SADNESS);
    kva_state_set_emotion(&state, KVA_EMOTION_CONCERN);
    CHECK(state.emotion_mix == progress);
    CHECK(state.previous_emotion == KVA_EMOTION_NEUTRAL);
    CHECK(state.pose_emotion == KVA_EMOTION_JOY);
    for (unsigned int i = 0u; i < 60u; ++i) kva_state_step(&state);
    CHECK(state.pose_emotion == KVA_EMOTION_CONCERN && state.emotion_mix == 1.0f);
    state.eye_pose = KVA_EYE_GAZE_LEFT;
    state.next_gaze_tick = state.tick + 100u;
    kva_state_step(&state);
    CHECK(state.gaze < 0.0f && state.gaze > -1.0f);
    kva_state_set_speaking(&state, true);
    const float previous = state.gaze;
    kva_state_step(&state);
    CHECK(state.gaze > previous && state.gaze < 0.0f);
    kva_state_set_motion_mode(&state, KVA_MOTION_NONE);
    CHECK(state.gaze == 0.0f && state.blink_amount == 0.0f);
    return true;
}

static bool test_speech_timeline(void)
{
    kva_speech_plan plan;
    kva_state state;
    uint32_t slow;
    CHECK(kva_speech_plan_build(&plan, "Mama, five blue moons!", 120));
    slow = plan.duration_ms;
    CHECK(kva_speech_plan_build(&plan, "Mama, five blue moons!", 240));
    CHECK(plan.duration_ms < slow);
    kva_state_init(&state, 42u, KVA_MOTION_FULL);
    kva_state_follow_speech(&state, &plan, 0u, true);
    CHECK(state.viseme == KVA_VISEME_CLOSED_MBP);
    bool saw_pause = false, saw_lip = false, saw_round = false;
    for (uint32_t ms = 0u; ms < plan.duration_ms; ms += 10u) {
        kva_state_follow_speech(&state, &plan, ms, true);
        kva_state_step(&state);
        saw_pause = saw_pause || state.viseme == KVA_VISEME_REST;
        saw_lip = saw_lip || state.viseme == KVA_VISEME_TEETH_FV;
        saw_round = saw_round || state.viseme == KVA_VISEME_ROUND_OUWQ;
    }
    CHECK(saw_pause && saw_lip && saw_round);
    kva_state_follow_speech(&state, &plan, plan.duration_ms + 1000u, true);
    for (unsigned int tick = 0u; tick < 120u; ++tick) kva_state_step(&state);
    CHECK(state.viseme == KVA_VISEME_REST); /* Never loop an exhausted phrase. */
    kva_state_follow_speech(&state, &plan, 0u, true);
    CHECK(state.viseme == KVA_VISEME_CLOSED_MBP); /* Identical next phrase restarts. */
    kva_state_follow_speech(&state, &plan, 20u, false);
    for (unsigned int tick = 0u; tick < 30u; ++tick) kva_state_step(&state);
    CHECK(state.viseme == KVA_VISEME_REST && state.mouth_amount == 0.0f);
    CHECK(kva_speech_plan_build(&plan, "猫 café 123", 0));
    CHECK(!kva_speech_plan_build(&plan, "\xff", 170));
    CHECK(plan.count == 0u);
    char limit[KVA_TEXT_CAPACITY + 2u];
    (void)memset(limit, 'a', sizeof limit - 1u);
    limit[sizeof limit - 1u] = '\0';
    CHECK(!kva_speech_plan_build(&plan, limit, 170));
    limit[KVA_TEXT_CAPACITY] = '\0';
    CHECK(kva_speech_plan_build(&plan, limit, 170));
    CHECK(plan.count <= KVA_SPEECH_CUES);
    return true;
}

int main(void)
{
    if (!test_emotions() || !test_determinism() || !test_motion_modes() ||
        !test_utf8() || !test_speech_timeline() || !test_expression_continuity())
        return EXIT_FAILURE;
    (void)puts("avatar state tests: PASS");
    return EXIT_SUCCESS;
}
