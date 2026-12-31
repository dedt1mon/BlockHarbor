/* Integer pixel geometry shared by the wizard and native layout tests. */
#pragma once

typedef struct {
    int labelX, labelY, labelWidth;
} PromptLayout;

static PromptLayout promptLayout(int width, int top, int height, int margin,
                                 int labelWidth, int labelHeight) {
    if (labelWidth > width - 2 * margin) labelWidth = width - 2 * margin;
    PromptLayout result = {
        (width - labelWidth) / 2, top + (height - labelHeight) / 2, labelWidth
    };
    return result;
}

/* Place the complete page in a single vertical flow. Measuring each label
 * twice with separate centre alignment left large gaps on short pages. */
typedef struct {
    int titleY, subtitleY, pageY, footerY, clientHeight;
} WizardLayout;

static WizardLayout wizardLayout(int margin, int title, int subtitle, int gap,
                                  int pageHeight, int footerHeight) {
    WizardLayout value;
    value.titleY = margin;
    value.subtitleY = margin + title + (subtitle ? gap : 0);
    value.pageY = value.subtitleY + subtitle + margin / 2;
    value.footerY = value.pageY + pageHeight;
    value.clientHeight = value.footerY + footerHeight;
    return value;
}

static int wizardStack(int pad, int count, const int *sizes, const int *gaps, int *tops) {
    int y = pad;
    for (int i = 0; i < count; ++i) {
        if (i) y += gaps[i];
        tops[i] = y;
        y += sizes[i];
    }
    return y + pad;
}

/* Work area coordinates may be negative on secondary monitors. Keep the
 * leading edge accessible even on a display smaller than the window. */
static int wizardCenter(int begin, int end, int extent) {
    int available = end - begin - extent;
    return begin + (available > 0 ? available / 2 : 0);
}

/* Artwork is decorative. On a short display give all available space to
 * controls before allocating the picture. Never stretch or crop the cube. */
static int wizardStrip(int width, int available) {
    int natural = (width * 184 + 540) / 1080;
    return natural <= available ? natural : 0;
}

/* The details log and folder picker share a proportional thumb. Units
 * are rows, not pixels. Use wide products for directories with many entries. */
typedef struct { int top, size, range; } WizardThumb;

static WizardThumb wizardThumb(int height, int minimum, int count, int visible, int first) {
    WizardThumb result = {0};
    if (visible < 1) visible = 1;
    if (height <= 1 || count <= visible) return result;
    result.range = count - visible;
    result.size = (int)(((long long)height * visible + count / 2) / count);
    if (result.size < minimum) result.size = minimum;
    if (result.size >= height) result.size = height - 1;
    if (first < 0) first = 0;
    if (first > result.range) first = result.range;
    result.top = (int)(((long long)first * (height - result.size) + result.range / 2) / result.range);
    return result;
}

static int wizardScrollTo(WizardThumb thumb, int height, int y) {
    int span = height - thumb.size;
    if (span <= 0 || y <= 0 || !thumb.range) return 0;
    if (y >= span) return thumb.range;
    return (int)(((long long)y * thumb.range + span / 2) / span);
}
