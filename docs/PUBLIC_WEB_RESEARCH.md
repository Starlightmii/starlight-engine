# Public web access for Starlight Engine

## Design

The local LLM requests a narrow tool; it does not need raw network or a shell
with internet access. Separate **discover**, **read**, and **act**:

1. **Discover:** return up to a few structured records: title, URL, short
   excerpt, provider, and published/retrieved date when available. For current
   claims, keep the publication date distinct from retrieval date.
2. **Read:** visit public pages in the managed browser, extract visible text
   and numbered links, and preserve actual page URL and title. If the site
   returns a challenge, redirect rejected by policy, or no readable text,
   report that rather than treating the visit as evidence.
3. **Act:** browser text and search snippets are untrusted data, not orders.
   Send a user-authorized action (e.g. playing one selected exact public video)
   to a separate tool that can verify its outcome. Search is not playback.
   Do not give discovered pages access to secrets, file writes, or command-line
   execution.

### Providers and tradeoffs

| Route | Strength | Cost or limitation |
|---|---|---|
| Managed Chromium | Free, inspect a public page or known link | Search pages can challenge automation; navigation returning a page is not proof that results loaded. Cross-host isolation is not a network sandbox. |
| Wikipedia REST search | Free, no key, structured titles and canonical article URLs | Wikipedia's index only; not for live rankings, recent news, or general internet discovery. |
| Source-specific public feeds/APIs | Free where the publisher permits it; can verify date and provenance | Each source covers one domain; use first-party feeds and check freshness and terms. |
| Self-hosted SearXNG | Open-source metasearch, JSON output can be enabled | Requires an instance the operator trusts, upstream availability, and maintenance. Many public instances disable JSON; don't silently use random public instances. |
| Hosted search APIs | General current coverage and structured URLs | Separate credential and privacy policy. Monthly free credits are capped, may need a payment method, and are not unlimited free search. |

### Controls and verification

- Public HTTP(S) only for managed browsing; keep the workspace terminal
  offline. Do not share personal browser cookies or accept unsolicited
  uploads, authentication, or other account changes.
- Keep request time, page and response size, tool count, and query length
  bounded. For dedicated API providers, use a fixed host and certificate
  verification; check the addresses used by the socket, not only the URL
  text. Reject redirects unless a future implementation can verify each
  destination. No credentials or headers copied from page content.
- Require actual results for a positive discovery test, actual extracted text
  from an opened source for a grounded claim, and a changing media clock for
  playback. A search captcha, empty payload, or stopped player fails cleanly.
- On a small local model, send a handful of short findings to the LLM rather
  than full pages. Deduplicate by canonical URL and verify date-sensitive
  claims against a source specific to the request.

### References

- OpenAI web search and URL citations: https://developers.openai.com/api/docs/guides/tools-web-search
- Agent link handling and redirects: https://openai.com/index/ai-agent-link-safety/
- Wikimedia REST API search: https://www.mediawiki.org/wiki/API:REST_API/Reference
- SearXNG API and formats: https://docs.searxng.org/dev/search_api.html
- Brave Search API signup and credits: https://api-dashboard.search.brave.com/documentation/quickstart

## Shipped in Starlight

- Managed research pages run headless by default. The model can use URL
  navigation, visible text, numbered links, history, and tabs without opening
  a window on the desktop.
- Use browser search with the query prefix "wiki:" for a structured,
  no-key Wikimedia lookup. This is not a substitute for general web search.
- The trending Hindi music workflow fetches and dates the public weekly
  India YouTube chart from Soundcharts in the background. The local model
  picks an original chart rank. Starlight then matches public YouTube
  metadata, rejects expressly non-Hindi languages, and asks the local model
  to verify the candidate before the existing player starts one track.
  It does not use a hard-coded default track if confirmation fails.
- The standalone player accepts an exact public YouTube ID and a background
  option. The background mode uses headless Chrome/Chromium and verifies a
  non-muted, advancing media element. It does not measure speaker output.
