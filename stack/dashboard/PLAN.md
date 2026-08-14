# Starlight Status Dashboard — Plan

## Goal

Local zero-dep Node web dashboard (port 4300) visualizing the whole Starlight ecosystem,
served by a single http server + one index.html. Polled by the browser every 5s.

## Target layout

```
dashboard/
  server.js          # zero-dep Node http server (port 4300), /api/status JSON
  index.html         # dark starry UI, Moonlight sprite, 5s auto-refresh
  img/moonlight_awe_01.png        (happy state)
  img/moonlight_crying_01.png     (sad state)
  img/moonlight_connecting_01.png (think state)
```

## API `/api/status` fields

- services: understory, pithagoras, starlight-ui, omniroute, moonlight-tts, guardian
  (`systemctl --user is-active <unit>.service`; guardian -> `moonlight-guardian.timer`)
- ports: 3800/4100/4200/9880/20128/4300 (`ss -ltn`)
- gpu: free + total MiB (`nvidia-smi`, free = total - used)
- spotify: status + "title - artist", graceful "off"
- vault: latest commit hash + uncommitted file count
- briefing: first 3 lines of newest `logs/briefings/*.md`
- healthy: derived (all primary services + all ports up)

## Sprite states

- happy (all green) -> awe
- sad (any service/port down) -> crying
- think (while fetching) -> connecting

## Ops integration

- `starlight-dashboard.service` (Restart=always), enable
- register port 4300 + service into `starlight-ops` skill + `OPS_GUIDE.md`
- vault commit via starlight-vault-sync.sh

## Verify

- curl /api/status | jq
- grim screenshot (Hyprland)
- stop starlight-ui briefly -> sprite flips to sad, restore -> happy
- Mi success line via moonlight MCP
