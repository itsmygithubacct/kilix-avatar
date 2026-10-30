/* Feature bands measured in the normalized 1024px Kilix artwork.
 * Columns follow the eye corners and irises; the five feature rows follow
 * brow top, brow bottom, upper lid, iris center and lower lid. Keeping their
 * topology and order lets the shared rasterizer move features before mixing.
 * No image analysis or face model runs during playback. */
enum { FACE_COLS = 19, FACE_ROWS = 15, FACE_POINTS = FACE_COLS * FACE_ROWS };
static const float face_rows[FACE_ROWS] = {0.0f, 64.0f, 220.0f, 400.0f, 480.0f, 520.0f, 550.0f, 610.0f, 680.0f, 710.0f, 748.0f, 780.0f, 835.0f, 930.0f, 1024.0f};
static const float face_cols[FACE_COLS] = {0.0f, 120.0f, 210.0f, 255.0f, 307.0f, 351.0f, 397.0f, 443.0f, 483.0f, 512.0f, 541.0f, 582.0f, 628.0f, 674.0f, 717.0f, 770.0f, 814.0f, 904.0f, 1024.0f};
static const float face_irises[KVA_EMOTION_COUNT][2] = {
    {397.0f, 628.0f},
    {388.0f, 641.0f},
    {396.0f, 632.0f},
    {397.0f, 629.0f},
    {398.0f, 631.0f},
    {397.0f, 628.0f},
    {386.0f, 639.0f},
    {400.0f, 658.0f},
};
static const float face_mouth[KVA_EMOTION_COUNT][2] = {
    {748.0f, 773.0f},
    {748.0f, 776.0f},
    {754.0f, 798.0f},
    {758.0f, 785.0f},
    {760.0f, 790.0f},
    {758.0f, 777.0f},
    {752.0f, 806.0f},
    {754.0f, 790.0f},
};
static const float face_features[KVA_EMOTION_COUNT][5][10] = {
    { /* neutral */
        {493.0f, 488.0f, 488.0f, 497.0f, 512.0f, 513.0f, 497.0f, 488.0f, 487.0f, 493.0f},
        {510.0f, 496.0f, 508.0f, 536.0f, 581.0f, 581.0f, 536.0f, 508.0f, 495.0f, 510.0f},
        {533.0f, 526.0f, 529.0f, 553.0f, 606.0f, 606.0f, 553.0f, 529.0f, 526.0f, 533.0f},
        {542.0f, 589.5f, 596.0f, 601.5f, 625.0f, 625.0f, 601.5f, 594.5f, 589.5f, 542.0f},
        {551.0f, 653.0f, 663.0f, 650.0f, 644.0f, 644.0f, 650.0f, 660.0f, 653.0f, 551.0f},
    },
    { /* joy */
        {534.0f, 505.0f, 493.0f, 486.0f, 508.0f, 508.0f, 486.0f, 493.0f, 505.0f, 535.0f},
        {551.0f, 538.0f, 529.0f, 536.0f, 561.0f, 563.0f, 536.0f, 529.0f, 536.0f, 552.0f},
        {574.0f, 563.0f, 558.0f, 566.0f, 609.0f, 609.0f, 566.0f, 558.0f, 561.0f, 575.0f},
        {580.0f, 600.5f, 602.5f, 606.0f, 626.5f, 627.5f, 606.0f, 602.5f, 600.5f, 581.0f},
        {586.0f, 638.0f, 647.0f, 646.0f, 644.0f, 646.0f, 646.0f, 647.0f, 640.0f, 587.0f},
    },
    { /* excitement */
        {492.0f, 473.0f, 460.0f, 463.0f, 476.0f, 475.0f, 462.0f, 460.0f, 471.0f, 492.0f},
        {509.0f, 489.0f, 488.0f, 506.0f, 547.0f, 544.0f, 504.0f, 488.0f, 488.0f, 509.0f},
        {532.0f, 524.0f, 527.0f, 546.0f, 593.0f, 587.0f, 544.0f, 527.0f, 524.0f, 532.0f},
        {538.5f, 586.5f, 591.0f, 597.0f, 617.5f, 618.0f, 596.0f, 588.5f, 586.5f, 538.0f},
        {545.0f, 649.0f, 655.0f, 648.0f, 642.0f, 649.0f, 648.0f, 650.0f, 649.0f, 544.0f},
    },
    { /* concern */
        {522.0f, 536.0f, 527.0f, 521.0f, 513.0f, 513.0f, 520.0f, 527.0f, 536.0f, 524.0f},
        {539.0f, 547.0f, 544.0f, 552.0f, 555.0f, 555.0f, 552.0f, 544.0f, 547.0f, 541.0f},
        {562.0f, 552.0f, 549.0f, 559.0f, 580.0f, 603.0f, 559.0f, 549.0f, 552.0f, 564.0f},
        {568.5f, 601.0f, 605.5f, 603.0f, 615.0f, 621.5f, 603.0f, 602.0f, 599.5f, 570.0f},
        {575.0f, 650.0f, 662.0f, 647.0f, 650.0f, 640.0f, 647.0f, 655.0f, 647.0f, 576.0f},
    },
    { /* sadness */
        {554.0f, 544.0f, 523.0f, 506.0f, 482.0f, 483.0f, 509.0f, 525.0f, 545.0f, 554.0f},
        {571.0f, 569.0f, 563.0f, 550.0f, 524.0f, 529.0f, 552.0f, 564.0f, 570.0f, 571.0f},
        {594.0f, 590.0f, 585.0f, 590.0f, 609.0f, 606.0f, 589.0f, 585.0f, 590.0f, 594.0f},
        {600.0f, 619.0f, 626.5f, 635.0f, 626.5f, 627.5f, 634.5f, 623.0f, 619.5f, 600.0f},
        {606.0f, 648.0f, 668.0f, 680.0f, 644.0f, 649.0f, 680.0f, 661.0f, 649.0f, 606.0f},
    },
    { /* determination */
        {511.0f, 516.0f, 527.0f, 541.0f, 547.0f, 546.0f, 539.0f, 526.0f, 517.0f, 511.0f},
        {528.0f, 529.0f, 555.0f, 588.0f, 609.0f, 609.0f, 588.0f, 555.0f, 530.0f, 528.0f},
        {551.0f, 551.0f, 560.0f, 593.0f, 614.0f, 614.0f, 593.0f, 560.0f, 552.0f, 551.0f},
        {558.0f, 601.5f, 610.0f, 620.5f, 620.0f, 627.0f, 620.5f, 608.0f, 601.0f, 557.0f},
        {565.0f, 652.0f, 660.0f, 648.0f, 626.0f, 640.0f, 648.0f, 656.0f, 650.0f, 563.0f},
    },
    { /* surprise */
        {540.0f, 437.0f, 430.0f, 430.0f, 434.0f, 434.0f, 430.0f, 430.0f, 437.0f, 540.0f},
        {557.0f, 477.0f, 469.0f, 471.0f, 500.0f, 499.0f, 471.0f, 468.0f, 478.0f, 557.0f},
        {580.0f, 530.0f, 524.0f, 531.0f, 574.0f, 572.0f, 531.0f, 524.0f, 530.0f, 580.0f},
        {615.0f, 587.0f, 535.5f, 601.0f, 595.5f, 592.0f, 601.0f, 535.5f, 587.0f, 615.0f},
        {650.0f, 644.0f, 547.0f, 671.0f, 617.0f, 612.0f, 671.0f, 547.0f, 644.0f, 650.0f},
    },
    { /* thoughtful */
        {505.0f, 511.0f, 497.0f, 480.0f, 459.0f, 507.0f, 520.0f, 529.0f, 529.0f, 524.0f},
        {522.0f, 523.0f, 523.0f, 523.0f, 508.0f, 547.0f, 547.0f, 542.0f, 542.0f, 541.0f},
        {545.0f, 538.0f, 542.0f, 552.0f, 580.0f, 575.0f, 565.0f, 560.0f, 560.0f, 564.0f},
        {557.0f, 592.0f, 588.5f, 609.0f, 615.0f, 585.0f, 609.5f, 600.0f, 604.5f, 572.5f},
        {569.0f, 646.0f, 635.0f, 666.0f, 650.0f, 595.0f, 654.0f, 640.0f, 649.0f, 581.0f},
    },
};

static void face_shape(unsigned int emotion, float points[FACE_POINTS][2])
{
    for (unsigned int row = 0u; row < FACE_ROWS; ++row) {
        for (unsigned int col = 0u; col < FACE_COLS; ++col) {
            float x = face_cols[col], y = face_rows[row];
            if (col >= 5u && col <= 7u) x = face_irises[emotion][0] + ((float)col - 6.0f) * 46.0f;
            if (col >= 11u && col <= 13u) x = face_irises[emotion][1] + ((float)col - 12.0f) * 46.0f;
            if (row >= 4u && row <= 8u) {
                if (col >= 3u && col <= 7u) y = face_features[emotion][row - 4u][col - 3u];
                if (col >= 11u && col <= 15u) y = face_features[emotion][row - 4u][col - 6u];
            }
            /* Bound the entire aperture, including the iris' colored lower
             * rim. A dark-pixel bound alone can stop inside a golden iris. */
            if (row == 8u && ((col >= 5u && col <= 6u) || (col >= 12u && col <= 13u))) y = 682.0f;
            if ((col == 8u || col == 10u) && row == 5u) y = 540.0f;
            if (col >= 7u && col <= 11u && (row == 10u || row == 11u)) y = face_mouth[emotion][row - 10u];
            if (emotion == KVA_EMOTION_THOUGHTFUL && col == 17u) {
                if (row == 1u) y = 220.0f;
                if (row == 2u) y = 320.0f;
            }
            points[row * FACE_COLS + col][0] = x;
            points[row * FACE_COLS + col][1] = y;
        }
    }
}
