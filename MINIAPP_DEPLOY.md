# Telegram Mini App deployment

The bot serves the Mini App API on port `8081`. Telegram opens the Mini App at
the public HTTPS URL in `MINI_APP_URL`; Caddy terminates TLS and proxies to it.

## DNS and HTTPS

1. In Cloudflare DNS, add an `A` record named `game` pointing to the VPS IPv4
   address. Keep it **DNS only** while setting up the first TLS certificate.
2. Install Caddy on the VPS and use `deploy/Caddyfile` as its site config. Caddy
   obtains and renews the HTTPS certificate automatically.
3. Allow inbound ports 80 and 443 in the VPS firewall. Keep port 8081 private.
4. Set `MINI_APP_URL=https://game.byaref.icu/` in the bot environment.
   For Docker Compose, the supplied file binds the app to localhost on the host.
   For a direct systemd install, keep `MINIAPP_BIND=127.0.0.1`.
5. Restart the bot and Caddy, then check `https://game.byaref.icu/health` for
   `{"ok": true}`.

## Bot setup

The bot sets its private chat menu button to the Mini App URL at startup. The
existing channel gate applies when users open the app and when they follow an
invite. Add the bot as an administrator in the required channel so Telegram can
verify membership. Room invites use the bot's `start=room_<code>` deep link;
the bot verifies channel membership in private chat, joins the room, and then
sends the room-opening button.

## Room behavior

Room codes contain 16 hexadecimal characters. The creator shares a Telegram bot
deep link; clicking it starts the bot if needed, prompts for channel membership,
and resumes into the room after verification. The app polls room state and
persists room and player state in the configured SQLite database. Back up the
same database file/volume as the rest of the bot.

## Smoke checks

```bash
curl -fsS https://game.byaref.icu/health
docker compose ps
journalctl -u vojehland -n 80 --no-pager
```

The app authenticates Telegram `initData` on every API request. Opening the web
URL outside Telegram intentionally cannot create or join a room.
