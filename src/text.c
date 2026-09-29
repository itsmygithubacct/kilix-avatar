#include "chat.h"

#include <fontconfig/fontconfig.h>
#include <ft2build.h>
#include FT_FREETYPE_H
#include <limits.h>
#include <stdlib.h>
#include <string.h>

static FT_Library library;
static FT_Face face;
static int face_size;
static FT_Face fallbacks[8];
static size_t fallback_count;

typedef struct cached_glyph {
    uint32_t scalar;
    int size, advance, left, top, width, height;
    unsigned char *coverage;
    bool color;
} cached_glyph;

/* Direct-mapped, bounded cache; collisions replace entries, never grow it. */
static cached_glyph glyphs[2048];

static uint32_t next_scalar(const char *text, size_t length, size_t *offset)
{
    uint32_t value;
    unsigned char c;
    unsigned int extra;
    if (*offset >= length) return 0u;
    c = (unsigned char)text[(*offset)++];
    if (c < 0x80u) return c;
    if ((c & 0xe0u) == 0xc0u) { value = c & 0x1fu; extra = 1u; }
    else if ((c & 0xf0u) == 0xe0u) { value = c & 0x0fu; extra = 2u; }
    else if ((c & 0xf8u) == 0xf0u) { value = c & 0x07u; extra = 3u; }
    else return 0xfffdu;
    while (extra-- > 0u) {
        if (*offset >= length || ((unsigned char)text[*offset] & 0xc0u) != 0x80u)
            return 0xfffdu;
        value = (value << 6) | ((unsigned char)text[(*offset)++] & 0x3fu);
    }
    return value;
}

bool kva_text_init(void)
{
    FcPattern *pattern;
    FcPattern *match;
    FcResult result;
    FcChar8 *file = NULL;
    bool ok = false;
    if (face != NULL) return true;
    if (FT_Init_FreeType(&library) != 0) return false;
    pattern = FcNameParse((const FcChar8 *)"sans:style=Regular");
    if (pattern == NULL) goto done;
    (void)FcConfigSubstitute(NULL, pattern, FcMatchPattern);
    FcDefaultSubstitute(pattern);
    match = FcFontMatch(NULL, pattern, &result);
    if (match != NULL) {
        if (FcPatternGetString(match, FC_FILE, 0, &file) == FcResultMatch)
            ok = FT_New_Face(library, (const char *)file, 0, &face) == 0;
        FcPatternDestroy(match);
    }
    FcPatternDestroy(pattern);
done:
    if (!ok) { FT_Done_FreeType(library); library = NULL; }
    return ok;
}

void kva_text_close(void)
{
    size_t index;
    for (index = 0u; index < sizeof glyphs / sizeof glyphs[0]; ++index) {
        free(glyphs[index].coverage);
        glyphs[index] = (cached_glyph){0};
    }
    for (index = 0u; index < fallback_count; ++index) FT_Done_Face(fallbacks[index]);
    fallback_count = 0u;
    if (face != NULL) FT_Done_Face(face);
    if (library != NULL) FT_Done_FreeType(library);
    face = NULL;
    library = NULL;
    face_size = 0;
    FcFini();
}

static FT_Face font_for(uint32_t scalar)
{
    size_t index;
    FcPattern *pattern, *match;
    FcCharSet *characters;
    FcChar8 *file = NULL;
    FcResult result;
    FT_Face replacement = NULL;
    if (FT_Get_Char_Index(face, scalar) != 0u) return face;
    for (index = 0u; index < fallback_count; ++index)
        if (FT_Get_Char_Index(fallbacks[index], scalar) != 0u) return fallbacks[index];
    if (fallback_count == sizeof fallbacks / sizeof fallbacks[0]) return face;
    pattern = FcPatternCreate();
    characters = FcCharSetCreate();
    if (pattern == NULL || characters == NULL) {
        if (pattern != NULL) FcPatternDestroy(pattern);
        if (characters != NULL) FcCharSetDestroy(characters);
        return face;
    }
    (void)FcCharSetAddChar(characters, scalar);
    (void)FcPatternAddCharSet(pattern, FC_CHARSET, characters);
    (void)FcConfigSubstitute(NULL, pattern, FcMatchPattern);
    FcDefaultSubstitute(pattern);
    match = FcFontMatch(NULL, pattern, &result);
    if (match != NULL) {
        if (FcPatternGetString(match, FC_FILE, 0, &file) == FcResultMatch &&
            FT_New_Face(library, (const char *)file, 0, &replacement) == 0) {
            if (FT_Get_Char_Index(replacement, scalar) == 0u) {
                FT_Done_Face(replacement);
                replacement = NULL;
            } else fallbacks[fallback_count++] = replacement;
        }
        FcPatternDestroy(match);
    }
    FcCharSetDestroy(characters);
    FcPatternDestroy(pattern);
    return replacement != NULL ? replacement : face;
}

static int glyph(sr_canvas *frame, int x, int y, uint32_t scalar,
                  int size, uint32_t color)
{
    cached_glyph *cached;
    int row;
    if (face == NULL || size < 1 || size > 64) return 0;
    if (scalar == '\t') scalar = ' ';
    /* These modify a neighboring scalar, not a visible cell by themselves.
     * Full emoji sequence shaping is outside this scalar renderer. */
    if (scalar == 0xfe0eu || scalar == 0xfe0fu || scalar == 0x200du || scalar == 0x200cu)
        return 0;
    cached = &glyphs[(scalar * 31u + (uint32_t)size * 257u) % 2048u];
    if (cached->size != size || cached->scalar != scalar) {
        FT_GlyphSlot slot;
        FT_Face selected = font_for(scalar);
        cached_glyph loaded = {0};
        bool fixed = false;
        size_t bytes;
        if (FT_Get_Char_Index(selected, scalar) == 0u) goto unsupported;
        if (selected != face || face_size != size) {
            if (FT_Set_Pixel_Sizes(selected, 0u, (FT_UInt)size) != 0) {
                int best = -1;
                int distance = INT_MAX;
                int index;
                for (index = 0; index < selected->num_fixed_sizes; ++index) {
                    const int height = selected->available_sizes[index].height;
                    const int delta = abs(height - size);
                    if (height > 0 && delta < distance) { best = index; distance = delta; }
                }
                if (best < 0 || FT_Select_Size(selected, best) != 0) goto unsupported;
                fixed = true;
            } else if (selected == face) face_size = size;
        }
        if (FT_Load_Char(selected, scalar, FT_LOAD_RENDER | FT_LOAD_COLOR) != 0) goto unsupported;
        slot = selected->glyph;
        if (slot->bitmap.width > 512u || slot->bitmap.rows > 512u) goto unsupported;
        loaded = (cached_glyph){ .scalar = scalar, .size = size,
            .advance = (int)(slot->advance.x >> 6), .left = slot->bitmap_left,
            .top = slot->bitmap_top, .width = (int)slot->bitmap.width,
            .height = (int)slot->bitmap.rows,
            .color = slot->bitmap.pixel_mode == FT_PIXEL_MODE_BGRA };
        if (loaded.color) {
            const int source_width = loaded.width;
            const int source_height = loaded.height;
            if (source_width == 0 || source_height == 0) goto unsupported;
            loaded.width = (source_width * size + source_height / 2) / source_height;
            if (loaded.width < 1) loaded.width = 1;
            if (loaded.width > 128) goto unsupported;
            loaded.height = size;
            loaded.advance = (loaded.advance * size + source_height / 2) / source_height;
            loaded.left = loaded.left * size / source_height;
            loaded.top = (loaded.top * size + source_height / 2) / source_height;
            if (loaded.advance < 1) loaded.advance = loaded.width;
            bytes = (size_t)loaded.width * (size_t)loaded.height * 4u;
            loaded.coverage = malloc(bytes);
            if (loaded.coverage == NULL) goto unsupported;
            for (row = 0; row < loaded.height; ++row) {
                int column;
                const int sy0 = row * source_height / loaded.height;
                int sy1 = (row + 1) * source_height / loaded.height;
                if (sy1 <= sy0) sy1 = sy0 + 1;
                for (column = 0; column < loaded.width; ++column) {
                    const int sx0 = column * source_width / loaded.width;
                    int sx1 = (column + 1) * source_width / loaded.width;
                    const size_t target = ((size_t)row * (size_t)loaded.width + (size_t)column) * 4u;
                    uint64_t blue = 0u, green = 0u, red = 0u, alpha = 0u;
                    int sy, sx;
                    if (sx1 <= sx0) sx1 = sx0 + 1;
                    for (sy = sy0; sy < sy1; ++sy) {
                        const int source_row = slot->bitmap.pitch < 0 ? source_height - sy - 1 : sy;
                        const unsigned char *line = slot->bitmap.buffer +
                            (size_t)source_row * (size_t)abs(slot->bitmap.pitch);
                        for (sx = sx0; sx < sx1; ++sx) {
                            const unsigned char *pixel = line + (size_t)sx * 4u;
                            blue += pixel[0]; green += pixel[1]; red += pixel[2]; alpha += pixel[3];
                        }
                    }
                    loaded.coverage[target] = (unsigned char)(alpha ? red * 255u / alpha : 0u);
                    loaded.coverage[target + 1u] = (unsigned char)(alpha ? green * 255u / alpha : 0u);
                    loaded.coverage[target + 2u] = (unsigned char)(alpha ? blue * 255u / alpha : 0u);
                    loaded.coverage[target + 3u] = (unsigned char)(alpha / (uint64_t)((sy1 - sy0) * (sx1 - sx0)));
                }
            }
        } else if (slot->bitmap.pixel_mode == FT_PIXEL_MODE_GRAY && !fixed) {
            bytes = (size_t)loaded.width * (size_t)loaded.height;
            if (bytes > 0u) {
                loaded.coverage = malloc(bytes);
                if (loaded.coverage == NULL) goto unsupported;
                for (row = 0; row < loaded.height; ++row) {
                    const int source_row = slot->bitmap.pitch < 0 ? loaded.height - row - 1 : row;
                    (void)memcpy(loaded.coverage + (size_t)row * (size_t)loaded.width,
                        slot->bitmap.buffer + (size_t)source_row * (size_t)abs(slot->bitmap.pitch),
                        (size_t)loaded.width);
                }
            }
        } else goto unsupported;
        free(cached->coverage);
        *cached = loaded;
        goto loaded_ok;
unsupported:
        free(loaded.coverage);
        if (scalar != (uint32_t)'?') return glyph(frame, x, y, '?', size, color);
        return size / 2;
loaded_ok:
        ;
    }
    if (frame != NULL && cached->coverage != NULL) {
        for (row = 0; row < cached->height; ++row) {
            int column;
            const int py = y + size - cached->top + row;
            if (py < frame->clip_y0 || py >= frame->clip_y1) continue;
            for (column = 0; column < cached->width; ++column) {
                const int px = x + cached->left + column;
                const size_t offset = (size_t)row * (size_t)cached->width + (size_t)column;
                if (cached->color) {
                    const unsigned char *pixel = cached->coverage + offset * 4u;
                    const uint32_t rgb = ((uint32_t)pixel[0] << 16) |
                                         ((uint32_t)pixel[1] << 8) | (uint32_t)pixel[2];
                    if (pixel[3] != 0u) sr_blend(frame, px, py, rgb, (float)pixel[3] / 255.0f);
                } else {
                    const unsigned char coverage = cached->coverage[offset];
                    if (coverage != 0u)
                        sr_blend(frame, px, py, color, (float)coverage / 255.0f);
                }
            }
        }
    }
    return cached->advance;
}

int kva_text_width(const char *text, size_t length, int size)
{
    size_t offset = 0u;
    int width = 0;
    while (offset < length)
        width += glyph(NULL, 0, 0, next_scalar(text, length, &offset), size, 0u);
    return width;
}

int kva_text_draw(sr_canvas *frame, int x, int y, const char *text,
                  size_t length, int size, uint32_t color)
{
    size_t offset = 0u;
    int width = 0;
    while (offset < length)
        width += glyph(frame, x + width, y, next_scalar(text, length, &offset), size, color);
    return width;
}

/* One shared line breaker keeps drawing, hit-testing and keyboard motion equal. */
static size_t line_end(const char *text, size_t length, size_t start,
                        int width, int size)
{
    size_t offset = start, end = start, space = start;
    int used = 0;
    bool overflow = false;
    while (offset < length && text[offset] != '\n') {
        const size_t before = offset;
        const uint32_t scalar = next_scalar(text, length, &offset);
        const int advance = glyph(NULL, 0, 0, scalar, size, 0u);
        if (used + advance > width && end > start) { overflow = true; break; }
        used += advance;
        end = offset;
        if (scalar == ' ' || scalar == '\t') space = before;
    }
    if (overflow && space > start) end = space;
    if (end == start && start < length && text[start] != '\n')
        (void)next_scalar(text, length, &end);
    return end;
}

static size_t next_line(const char *text, size_t end)
{
    return end + (text[end] == '\n' || text[end] == ' ' || text[end] == '\t' ? 1u : 0u);
}

int kva_text_wrap(sr_canvas *frame, int x, int y, int width, const char *text,
                  int size, uint32_t color, int cursor, int *cursor_x, int *cursor_y)
{
    const size_t length = strlen(text);
    const int line_height = size + 9;
    size_t start = 0u;
    int line_y = y;
    if (width < size) width = size;
    for (;;) {
        const size_t end = line_end(text, length, start, width, size);
        if (frame != NULL && line_y + line_height >= frame->clip_y0 && line_y < frame->clip_y1)
            (void)kva_text_draw(frame, x, line_y, text + start, end - start, size, color);
        if (cursor >= 0 && (size_t)cursor >= start && (size_t)cursor <= end) {
            if (cursor_x != NULL) *cursor_x = x + kva_text_width(text + start, (size_t)cursor - start, size);
            if (cursor_y != NULL) *cursor_y = line_y;
        }
        line_y += line_height;
        if (end >= length) break;
        start = next_line(text, end);
    }
    return line_y - y;
}

size_t kva_text_hit_test(const char *text, int width, int size, int x, int y)
{
    const size_t length = strlen(text);
    const int line_height = size + 9;
    size_t start = 0u;
    if (size < 1 || size > 64) return 0u;
    if (width < size) width = size;
    if (y < 0) y = 0;
    for (;;) {
        const size_t end = line_end(text, length, start, width, size);
        if (y < line_height) {
            size_t offset = start;
            int used = 0;
            while (offset < end) {
                const size_t before = offset;
                const uint32_t scalar = next_scalar(text, length, &offset);
                const int advance = glyph(NULL, 0, 0, scalar, size, 0u);
                if (x <= used + advance / 2) return before;
                used += advance;
                /* A hard-wrap boundary is drawn on the following line. Keep
                 * a click on this row at its last visible caret position. */
                if (offset == end && end < length && next_line(text, end) == end)
                    return before;
            }
            return end;
        }
        if (end >= length) return length;
        start = next_line(text, end);
        y -= line_height;
    }
}

size_t kva_text_move_vertical(const char *text, int width, int size,
                              size_t cursor, int direction, int *preferred_x)
{
    int x = 0, y = 0;
    const int line_height = size + 9;
    const int height = kva_text_wrap(NULL, 0, 0, width, text, size, 0u,
                                     (int)cursor, &x, &y);
    if (*preferred_x < 0) *preferred_x = x;
    y += direction < 0 ? -line_height : line_height;
    if (y < 0 || y >= height) return cursor;
    return kva_text_hit_test(text, width, size, *preferred_x, y);
}
