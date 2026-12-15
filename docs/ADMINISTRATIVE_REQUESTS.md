# Administrative requests

Full system access is ordinary Linux-user execution. The service remains
unprivileged; its shell and managed processes retain the no-new-privileges
guard. This is independent of the model provider.

When an owner explicitly requests an administrative operation, the native
admin_command capability can prepare an exact proposal. It supports named
system service and Arch package operations and an explicit installed system
executable with its literal arguments (operation=exec, without sudo). There
is no automatic shell interpretation, credential collection, unattended
root execution, or sudoers modification.

Review the exact pending operation in F9. The Review in terminal button
requests an independent Kitty terminal for that exact approval ID; it does
not approve the operation. Alternatively, run starlight desktop pending and
starlight desktop approve ID in your own independent interactive terminal.
The CLI displays the exact command, requires typing ADMIN ID, then invokes the
normal sudo binary with the fixed typed arguments. Normal sudo authentication
and policy apply. The engine never reads a password. F9 and the HTTP approval
API may deny but cannot execute an administrative proposal. A guarded terminal
cannot elevate even if it tries to simulate approval. Review expires after ten
minutes; status reports the actual recorded exit code, not an inferred success.

Do not run the whole voice, browser, model, or user interface process as root.
Commands outside the supported proposal contract still require manual
administration or a separate policy-limited service. No privileged operation was performed
during the repair acceptance tests.
