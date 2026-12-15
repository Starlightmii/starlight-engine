/* Local, process-owned PipeWire WebRTC echo-cancel graph.
 * No daemon configuration, defaults, recording files or networking. */
#include <pipewire/pipewire.h>
#include <pipewire/impl-module.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <unistd.h>

static void quit(void *data, int signal_number) {
    (void)signal_number;
    pw_main_loop_quit(data);
}
static void destroyed(void *data) {
    pw_main_loop_quit(data);
}
static const struct pw_impl_module_events events = {
    PW_VERSION_IMPL_MODULE_EVENTS,
    .destroy = destroyed,
};

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    pid_t parent = getppid();
    if (prctl(PR_SET_PDEATHSIG, SIGTERM) < 0 || getppid() != parent) return 3;
    pw_init(&argc, &argv);
    struct pw_main_loop *loop = pw_main_loop_new(NULL);
    if (!loop) return 4;
    struct pw_loop *pwloop = pw_main_loop_get_loop(loop);
    pw_loop_add_signal(pwloop, SIGTERM, quit, loop);
    pw_loop_add_signal(pwloop, SIGINT, quit, loop);
    struct pw_context *ctx = pw_context_new(pwloop,
        pw_properties_new(PW_KEY_CONFIG_NAME, "client.conf", NULL), 0);
    if (!ctx) { pw_main_loop_destroy(loop); return 5; }
    struct pw_impl_module *mod = pw_context_load_module(ctx,
        "libpipewire-module-echo-cancel", argv[1], NULL);
    if (!mod) {
        fprintf(stderr, "Could not load native echo cancellation module\n");
        pw_context_destroy(ctx); pw_main_loop_destroy(loop); pw_deinit(); return 6;
    }
    struct spa_hook listener;
    pw_impl_module_add_listener(mod, &listener, &events, loop);
    puts("AEC_MODULE_LOADED");
    fflush(stdout);
    int rc = pw_main_loop_run(loop);
    pw_context_destroy(ctx);
    pw_main_loop_destroy(loop);
    pw_deinit();
    return rc < 0 ? 7 : 0;
}

