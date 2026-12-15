# Linux terminal and managed browser controls

Both personas use the same desktop-control module. These are explicit local
requests, not actions inferred from old chat messages or web page instructions.

## Terminal

Ask through speech or the chat box: "check GPU usage", "check disk space",
"check RAM", "run uname -s", or "terminal: lsblk". Fixed read-only diagnostics
are executed directly, with a bounded timeout and output.

For other executables use "terminal: COMMAND" (the exact command) or
"terminal plan TASK" (the local model proposes one command).
A proposal is NOT executed. In a real interactive terminal:

    starlight desktop pending
    starlight desktop approve ID
    starlight desktop cancel ID

Review the exact argument list and working directory, then type the
confirmation shown. Approval expires after ten minutes and is single-use.
No model tool can approve a command. Commands run as your ordinary account,
not with root privileges. Pipelines, redirection, shell expansion and
privileged commands belong in your own terminal. The human-approved
command is not sandboxed; review it carefully. There is no persistent
capture of the human-approved terminal's output.

## Browser

Use "browser open example.com" or "browser search Arch Linux wiki".
Search uses public DuckDuckGo pages, with no search API key or subscription;
site availability and any rate limits still apply. For verified, structured
reference discovery, use "browser search wiki: Arch Linux". This queries the
[public MediaWiki REST API](https://www.mediawiki.org/wiki/API:REST_API/Reference)
on English Wikipedia without an account or key. It returns up to five article
titles, short excerpts and direct links. "Browser click 1" then opens the first
article in managed Chromium. Only the query is sent; no chat history, account
cookies or local files are sent with it. This searches Wikipedia, not the whole
web. The article browser is separate from the provider and still uses the
normal browsing constraints.

Use "browser read" and
"browser read 2" for successive chunks, "browser links" then "browser click 2"
(or the exact visible label), "browser back", "browser forward", "browser reload",
and "browser scroll down". Use "browser new tab", "browser tabs", "browser tab 1",
and "browser close tab" to manage tabs. "Browser status" checks the session and
"browser close" closes it without touching your normal browser. Common model
protocol aliases such as navigate, new_tab and switch_tab are accepted.

A separate Chromium context is created only when needed. Existing browser
profiles, cookies, logins and windows are not attached. Browser control
is limited to public HTTP/HTTPS navigation, reading visible text, links,
scrolling and tabs. It does not submit forms, enter credentials, perform
purchases, execute model-supplied JavaScript, access private network URLs
or enable downloads. Automatic HTTP redirects are blocked, including for
page resources; if a site redirects, open its final public URL directly.
GET navigation can still cause website side effects. DNS screening is not
connection-level network isolation; these checks are not a complete sandbox.

Install prerequisites on a provisioned Linux host:

    python -m pip install -r engines/voice/desktop/requirements.txt

Install Chromium using your distribution's package manager if missing.
A graphical user session is needed for a visible window; otherwise the
managed browser runs headless.

The engine's local owner routing is not biometric authentication. A person
with access to the machine can ask for limited read-only actions, but
unrestricted commands require a separate human terminal review.

### Browser-free internet speed check

Say "Calculate my internet speed" or run
"python3 engines/voice/desktop/network_speed.py --json" in the project checkout.
The diagnostic transfers at most 10 MB of fixed test data from Cloudflare,
writes no download to disk, and reports download throughput only. It neither
launches a browsing session nor uses the model to guess a result. The sample
measures throughput to a single test endpoint, not Wi-Fi link rate, upload,
or the maximum speed of the ISP plan.

### Choosing the right terminal

- The workspace terminal runs Python, Bash, and build/test commands inside
  the isolated workspace. Select an existing relative project subfolder
  using the terminal tool's "cwd" field. The receipt records which folder
  ran the command. Normal workspace execution does not reach the host's
  personal files or network.
- The host diagnostic tool reads the real PC: uptime, memory, disk, CPU,
  GPU, and the Starlight voice/ASR/LLM/TTS service state. It accepts a
  diagnostic name, not a shell command.
- For a task that needs the real Linux shell, Starlight prepares a reviewed
  proposal. In your own terminal use "starlight desktop approve ID",
  read the exact command and working directory, and confirm only if
  expected. Proposals are not execution receipts. They cannot be
  auto-approved by the model, and normal-user execution does not elevate
  privileges.
