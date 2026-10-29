#include "kilix_avatar.h"

#include <math.h>
#include <string.h>

static unsigned char lower_ascii(unsigned char value)
{
    return value >= 'A' && value <= 'Z' ? (unsigned char)(value + ('a' - 'A')) : value;
}

static bool vowel(unsigned char value)
{
    return value == 'a' || value == 'e' || value == 'i' || value == 'o' ||
           value == 'u' || value == 'y';
}

static bool letter(unsigned char value)
{
    return (value >= 'a' && value <= 'z') || (value >= '0' && value <= '9') || value >= 0x80u;
}

static bool cue(kva_speech_plan *plan, kva_viseme pose, uint32_t duration,
                 float emphasis, unsigned int rate)
{
    duration = (duration * 170u + rate / 2u) / rate;
    if (duration < 25u) duration = 25u;
    if (plan->count >= KVA_SPEECH_CUES) return false;
    plan->duration_ms += duration;
    plan->cues[plan->count++] = (kva_speech_cue){plan->duration_ms, pose, emphasis};
    return true;
}

bool kva_speech_plan_build(kva_speech_plan *plan, const char *text, int rate)
{
    size_t length = 0u;
    size_t index;
    bool word_vowel = false;
    unsigned int speed = rate > 0 ? (unsigned int)rate : 170u;
    if (plan == NULL) return false;
    plan->count = 0u;
    plan->duration_ms = 0u;
    if (text == NULL) return false;
    while (length <= KVA_TEXT_CAPACITY && text[length] != '\0') ++length;
    if (length == 0u || length > KVA_TEXT_CAPACITY || !kva_utf8_validate(text, length)) return false;
    if (speed < 80u) speed = 80u;
    if (speed > 400u) speed = 400u;
    for (index = 0u; index < length; ++index) {
        const unsigned char c = lower_ascii((unsigned char)text[index]);
        const unsigned char next = lower_ascii((unsigned char)text[index + 1u]);
        kva_viseme pose = KVA_VISEME_REST;
        uint32_t duration = 50u;
        float emphasis = 0.18f;
        bool pair = false;
        if (c == '\'' && index > 0u && letter(next)) continue;
        if (!letter(c)) {
            word_vowel = false;
            if (c == '.' || c == '?' || c == '!') duration = 320u;
            else if (c == ',' || c == ';' || c == ':') duration = 180u;
            else if (c == '-' || c == '\n') duration = 100u;
            else duration = 40u;
            if (c == '!' && plan->count > 0u) {
                size_t back = plan->count;
                while (back > 0u && plan->cues[back - 1u].viseme != KVA_VISEME_REST) {
                    --back;
                    plan->cues[back].emphasis = fminf(1.0f, plan->cues[back].emphasis * 1.25f);
                }
            }
            /* Runs of punctuation/whitespace are one pause, not a long
             * unintended silence for e.g. an ellipsis or formatted text. */
            if (plan->count > 0u && plan->cues[plan->count - 1u].viseme == KVA_VISEME_REST) {
                continue;
            }
            emphasis = 0.0f;
        } else if (c >= 0x80u) {
            while (index + 1u < length && ((unsigned char)text[index + 1u] & 0xc0u) == 0x80u) ++index;
            pose = KVA_VISEME_OPEN_AH;
            duration = 160u;
            emphasis = 0.45f;
        } else if (c >= '0' && c <= '9') {
            pose = KVA_VISEME_OPEN_AH;
            duration = 190u;
            emphasis = 0.5f;
        } else if ((c == 't' && next == 'h') || (c == 'p' && next == 'h')) {
            pose = c == 't' ? KVA_VISEME_TONGUE_LTH : KVA_VISEME_TEETH_FV;
            duration = 75u;
            pair = true;
        } else if ((c == 's' || c == 'c') && next == 'h') {
            pose = KVA_VISEME_WIDE_EI;
            duration = 75u;
            pair = true;
        } else if (c == 'e' && !letter(next) && word_vowel && index > 1u &&
                   lower_ascii((unsigned char)text[index - 1u]) != 'l') {
            continue; /* Common silent final e; deliberately not a dictionary. */
        } else if (vowel(c)) {
            pose = c == 'a' ? KVA_VISEME_OPEN_AH :
                   c == 'o' || c == 'u' ? KVA_VISEME_ROUND_OUWQ : KVA_VISEME_WIDE_EI;
            duration = 115u;
            emphasis = word_vowel ? 0.65f : 0.85f;
            word_vowel = true;
            if (vowel(next)) {
                pair = true;
                duration = 160u;
                if (c == 'e') pose = KVA_VISEME_WIDE_EI;
                else if (c == 'o' || c == 'u') pose = KVA_VISEME_ROUND_OUWQ;
            }
        } else {
            if (c == 'm' || c == 'b' || c == 'p') pose = KVA_VISEME_CLOSED_MBP;
            else if (c == 'f' || c == 'v') pose = KVA_VISEME_TEETH_FV;
            else if (c == 'l' || c == 't' || c == 'd' || c == 'n') pose = KVA_VISEME_TONGUE_LTH;
            else if (c == 'w' || c == 'q') pose = KVA_VISEME_ROUND_OUWQ;
            else if (c == 's' || c == 'z' || c == 'j') pose = KVA_VISEME_WIDE_EI;
            else pose = KVA_VISEME_OPEN_AH;
            pair = c == next || (c == 'q' && next == 'u');
        }
        if (!cue(plan, pose, duration, emphasis, speed)) goto failed;
        if (pair) ++index;
    }
    if (plan->count == 0u) return false;
    return true;
failed:
    plan->count = 0u;
    plan->duration_ms = 0u;
    return false;
}

void kva_state_follow_speech(kva_state *state, const kva_speech_plan *plan,
                             uint64_t elapsed_ms, bool playing)
{
    kva_viseme pose = KVA_VISEME_REST;
    float emphasis = 0.0f;
    size_t low = 0u;
    size_t high;
    if (state == NULL) return;
    kva_state_set_speaking(state, playing);
    state->speech_driven = plan != NULL && plan->count > 0u;
    if (!state->speech_driven) {
        state->speech_emphasis = 0.0f;
        return;
    }
    high = plan->count;
    if (playing && elapsed_ms < plan->duration_ms) {
        while (low < high) {
            const size_t middle = low + (high - low) / 2u;
            if (plan->cues[middle].end_ms <= elapsed_ms) low = middle + 1u;
            else high = middle;
        }
        if (low < plan->count) {
            const uint32_t start = low == 0u ? 0u : plan->cues[low - 1u].end_ms;
            const float phase = (float)(elapsed_ms - start) /
                (float)(plan->cues[low].end_ms - start);
            pose = plan->cues[low].viseme;
            emphasis = plan->cues[low].emphasis * sinf(phase * 3.14159265f);
        }
    }
    if (state->viseme != pose) {
        state->previous_viseme = state->viseme;
        state->viseme = pose;
        state->viseme_mix = 0.0f;
    }
    state->speech_emphasis = emphasis;
}
