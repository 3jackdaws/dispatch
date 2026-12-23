/*
 * Voice Agent host. The bundle's own executable (Contents/MacOS/Voice Agent) loads the
 * Python runtime from Contents/lib and runs the app's entry script inside this process,
 * so macOS (Activity Monitor, Login Items, TCC prompts) sees the app, not "python".
 *
 * The same executable runs both processes of the app, with different arguments:
 *   "Voice Agent"            the UI (menu bar, HUD, web UI window), started by local.voice-agent-ui
 *   "Voice Agent" --service  the service (speech, TTS, HTTP on 127.0.0.1:8881), started by local.voice-agent
 * Every argument after the executable is passed to the entry script as sys.argv[1:].
 */
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef int (*py_bytes_main_t)(int, char **);

int main(int argc, char **argv) {
    char exe[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) != 0) {
        fprintf(stderr, "voice-agent: executable path too long\n");
        return 70;
    }
    char real[PATH_MAX];
    if (!realpath(exe, real)) {
        strncpy(real, exe, sizeof(real) - 1);
    }
    /* real = .../Contents/MacOS/Voice Agent; contents = .../Contents */
    char contents[PATH_MAX];
    strncpy(contents, real, sizeof(contents) - 1);
    contents[sizeof(contents) - 1] = 0;
    char *slash = strrchr(contents, '/');
    if (slash) *slash = 0;      /* .../Contents/MacOS */
    slash = strrchr(contents, '/');
    if (slash) *slash = 0;      /* .../Contents */

    char lib[PATH_MAX];
    snprintf(lib, sizeof(lib), "%s/lib/libpython3.12.dylib", contents);
    void *h = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (!h) {
        fprintf(stderr, "voice-agent: cannot load %s: %s\n", lib, dlerror());
        return 71;
    }
    py_bytes_main_t py_main = (py_bytes_main_t)dlsym(h, "Py_BytesMain");
    if (!py_main) {
        fprintf(stderr, "voice-agent: Py_BytesMain not found: %s\n", dlerror());
        return 72;
    }

    char entry[PATH_MAX];
    snprintf(entry, sizeof(entry), "%s/Resources/voice-agent/entry.py", contents);

    /* Python finds its prefix (Contents/lib/python3.12) from argv[0], so argv[0] is the bundle executable. */
    int n = argc + 1;  /* [real, entry, the arguments after this executable] */
    char **pyargv = calloc((size_t)n + 1, sizeof(char *));
    if (!pyargv) return 73;
    pyargv[0] = real;
    pyargv[1] = entry;
    for (int i = 1; i < argc; i++) pyargv[i + 1] = argv[i];
    setenv("PYTHONDONTWRITEBYTECODE", "1", 0);
    return py_main(n, pyargv);
}
