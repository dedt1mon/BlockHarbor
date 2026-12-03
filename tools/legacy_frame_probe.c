/* Opt-in Linux acceptance instrumentation; never loaded by the launcher.
 * Build: gcc -O2 -shared -fPIC -o legacy_frame_probe.so legacy_frame_probe.c -ldl -pthread
 * Set LD_PRELOAD to this .so only for the isolated test JVM, BH_FRAME_LOG to
 * a NEW CSV path and BH_FRAME_CONTROL to an absent marker. Create the marker
 * after world warm-up; remove it to stop and flush. CSV measures intervals
 * between actual GLX/EGL presentation calls, not GPU/display completion.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <pthread.h>

typedef void *(*lookup_fn)(void *, const char *);
typedef void *(*proc_fn)(const unsigned char *);
typedef void (*glx_swap_fn)(void *, unsigned long);
typedef unsigned int (*egl_swap_fn)(void *, void *);
static lookup_fn real_lookup;
static proc_fn real_glx_proc, real_glx_proc_arb, real_egl_proc;
static glx_swap_fn real_glx_swap;
static egl_swap_fn real_egl_swap;
static pthread_mutex_t guard = PTHREAD_MUTEX_INITIALIZER;
static FILE *output;
static uint64_t previous;
static int finished;

static uint64_t monotonic_ns(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + now.tv_nsec;
}

static void record_swap(const char *api, uintptr_t surface) {
    const char *control = getenv("BH_FRAME_CONTROL");
    const char *path = getenv("BH_FRAME_LOG");
    struct stat marker;
    uint64_t now = monotonic_ns();
    if (!control || !path || !now) return;
    pthread_mutex_lock(&guard);
    if (stat(control, &marker) != 0 || !S_ISREG(marker.st_mode)) {
        if (output) { fclose(output); output = NULL; finished = 1; }
        previous = 0;
        pthread_mutex_unlock(&guard);
        return;
    }
    if (!output && !finished) {
        output = fopen(path, "wx"); /* Never replace an earlier measurement. */
        if (output) {
            setvbuf(output, NULL, _IOFBF, 65536);
            fputs("ProcessID,ThreadID,SwapChainAddress,API,MonotonicNs,MsBetweenPresents\n", output);
        } else { finished = 1; }
    }
    if (output && (!previous || now > previous)) {
        /* Keep the initial zero row so a different first surface/thread cannot
         * disappear from provenance. The analyser rejects mixed raw captures. */
        fprintf(output, "%ld,%ld,0x%lx,%s,%llu,%.6f\n", (long)getpid(), (long)syscall(SYS_gettid),
                (unsigned long)surface, api, (unsigned long long)now,
                previous ? (double)(now - previous) / 1000000.0 : 0.0);
    }
    previous = now;
    pthread_mutex_unlock(&guard);
}

static void hooked_glx_swap(void *display, unsigned long drawable) {
    record_swap("GLX", drawable);
    if (real_glx_swap) real_glx_swap(display, drawable);
}

static unsigned int hooked_egl_swap(void *display, void *surface) {
    record_swap("EGL", (uintptr_t)surface);
    return real_egl_swap ? real_egl_swap(display, surface) : 0;
}

static void *intercept(const char *name, void *address);
static void *hooked_glx_proc(const unsigned char *name) {
    return intercept((const char *)name, real_glx_proc ? real_glx_proc(name) : NULL);
}
static void *hooked_glx_proc_arb(const unsigned char *name) {
    return intercept((const char *)name, real_glx_proc_arb ? real_glx_proc_arb(name) : NULL);
}
static void *hooked_egl_proc(const unsigned char *name) {
    return intercept((const char *)name, real_egl_proc ? real_egl_proc(name) : NULL);
}

static void *intercept(const char *name, void *address) {
    if (!address || !name) return address;
    if (!strcmp(name, "glXSwapBuffers")) {
        if (address != (void *)hooked_glx_swap) real_glx_swap = (glx_swap_fn)address;
        return (void *)hooked_glx_swap;
    }
    if (!strcmp(name, "eglSwapBuffers")) {
        if (address != (void *)hooked_egl_swap) real_egl_swap = (egl_swap_fn)address;
        return (void *)hooked_egl_swap;
    }
    if (!strcmp(name, "glXGetProcAddress")) {
        if (address != (void *)hooked_glx_proc) real_glx_proc = (proc_fn)address;
        return (void *)hooked_glx_proc;
    }
    if (!strcmp(name, "glXGetProcAddressARB")) {
        if (address != (void *)hooked_glx_proc_arb) real_glx_proc_arb = (proc_fn)address;
        return (void *)hooked_glx_proc_arb;
    }
    if (!strcmp(name, "eglGetProcAddress")) {
        if (address != (void *)hooked_egl_proc) real_egl_proc = (proc_fn)address;
        return (void *)hooked_egl_proc;
    }
    return address;
}

void *dlsym(void *handle, const char *name) {
    if (!real_lookup) real_lookup = (lookup_fn)dlvsym(RTLD_NEXT, "dlsym", "GLIBC_2.2.5");
    return intercept(name, real_lookup ? real_lookup(handle, name) : NULL);
}

__attribute__((destructor)) static void finish(void) {
    if (output) { fclose(output); output = NULL; }
}
